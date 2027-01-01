"""Apply a generation-fenced Worker inspection observation."""

from datetime import timedelta
from typing import ClassVar
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.errors import DomainError
from hub.domain.source_control.source_preparation import (
    SourceInspection,
    SourcePreparation,
    SourcePreparationStatus,
)
from ownlayer_contracts.source_control import SourcePreparationResultMessage, prepare_source


class SourcePreparationResultApplied(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    applied: bool


class CompleteSourcePreparationCommand(BaseModel, Command[SourcePreparationResultApplied]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.source_preparation.result", mode="internal"
    )

    message: SourcePreparationResultMessage


@command_handler(CompleteSourcePreparationCommand)
class CompleteSourcePreparationHandler:
    def __init__(
        self,
        preparations: SourcePreparationRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._preparations = preparations
        self._outbox = outbox

    async def execute(
        self, command: CompleteSourcePreparationCommand
    ) -> SourcePreparationResultApplied:
        message = command.message
        preparation = await self._preparations.get_for_update(
            project_id=message.project_id,
            preparation_id=message.preparation_id,
        )
        if preparation is None:
            raise HubApplicationError(
                "source_preparation_not_found", "Source preparation was not found", kind="not_found"
            )
        if message.generation != preparation.generation:
            return SourcePreparationResultApplied(applied=False)
        if preparation.status in {
            SourcePreparationStatus.SUCCEEDED,
            SourcePreparationStatus.FAILED,
            SourcePreparationStatus.CANCELLED,
        }:
            if _matches_terminal(preparation, message):
                return SourcePreparationResultApplied(applied=False)
            raise _stale_result()
        if preparation.status is not SourcePreparationStatus.PENDING:
            raise _stale_result()

        now = await self._preparations.current_time()
        token = uuid4()
        try:
            claimed = preparation.claim(token=token, now=now, duration=timedelta(minutes=5))
        except DomainError:
            updated = preparation.expire(now=now)
        else:
            if message.outcome == "succeeded":
                assert message.inspection is not None
                observation = message.inspection
                inspection = SourceInspection(
                    source_revision=SourceRevision(observation.commit_sha),
                    archive_sha256=observation.archive_sha256,
                    expanded_size_bytes=observation.expanded_size_bytes,
                    application_type=observation.application_type,
                    detected_frameworks=observation.detected_frameworks,
                    dockerfile_paths=observation.dockerfile_paths,
                    dependency_manifest_paths=observation.dependency_manifest_paths,
                    ci_workflow_paths=observation.ci_workflow_paths,
                    deployment_configuration_paths=observation.deployment_configuration_paths,
                    warnings=observation.warnings,
                    path_lists_truncated=observation.path_lists_truncated,
                    manifest_scan_limited=observation.manifest_scan_limited,
                    application_module=observation.application_module,
                    dependency_manifest_path=observation.dependency_manifest_path,
                )
                updated = claimed.succeed(token=token, now=now, result=inspection)
            else:
                updated = claimed.fail(
                    token=token,
                    now=now,
                    error_code=message.error_code or "source_preparation_failed",
                    retryable=message.retryable,
                )

        if not await self._preparations.save(updated, expected_version=preparation.version):
            raise _stale_result()
        if updated.status is SourcePreparationStatus.PENDING:
            await self._outbox.schedule(
                prepare_source(updated.id, updated.generation, updated.project_id)
            )
        return SourcePreparationResultApplied(applied=True)


def _matches_terminal(
    preparation: SourcePreparation,
    message: SourcePreparationResultMessage,
) -> bool:
    if message.outcome == "succeeded":
        if (
            message.inspection is None
            or preparation.status is not SourcePreparationStatus.SUCCEEDED
        ):
            return False
        inspection = preparation.result
        return bool(
            inspection is not None
            and inspection.source_revision.commit_sha == message.inspection.commit_sha
            and inspection.archive_sha256 == message.inspection.archive_sha256
        )
    return (
        preparation.status is SourcePreparationStatus.FAILED
        and preparation.failure_code == message.error_code
    )


def _stale_result() -> HubApplicationError:
    return HubApplicationError(
        "source_preparation_result_stale",
        "Source preparation result no longer matches the accepted generation",
        kind="conflict",
    )
