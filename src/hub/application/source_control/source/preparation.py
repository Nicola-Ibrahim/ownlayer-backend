"""Request and read durable repository source preparation."""

import re
from datetime import datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.source_control import ConnectedRepositoryRepository
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.messages.source_control import SourcePreparationRequested
from hub.application.shared.errors import HubApplicationError
from hub.domain.source_control.source_preparation import (
    SourceInspection,
    SourcePreparation,
    SourcePreparationStatus,
)
from shared.mediator import AuthorizationMetadata, Command, Query, command_handler, query_handler


class SourceInspectionResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    commit_sha: str
    archive_sha256: str
    expanded_size_bytes: int
    application_type: str
    detected_frameworks: tuple[str, ...]
    dockerfile_paths: tuple[str, ...]
    dependency_manifest_paths: tuple[str, ...]
    ci_workflow_paths: tuple[str, ...]
    deployment_configuration_paths: tuple[str, ...]
    warnings: tuple[str, ...]
    path_lists_truncated: bool
    manifest_scan_limited: bool
    application_module: str | None
    dependency_manifest_path: str | None


class SourcePreparationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    preparation_id: UUID
    project_id: UUID
    repository_id: UUID
    requested_ref: str
    status: SourcePreparationStatus
    generation: int
    attempts: int
    created_at: datetime
    completed_at: datetime | None
    failure_code: str | None
    inspection: SourceInspectionResult | None
    application_module: str | None
    dependency_manifest_path: str | None


class RequestSourcePreparationCommand(BaseModel, Command[SourcePreparationResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.source_preparations.request", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    ref: str = Field(min_length=1, max_length=255)
    application_module: str | None = Field(
        default=None,
        max_length=255,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$",
        description=(
            "Set module:app explicitly when static FastAPI entry-point detection is ambiguous."
        ),
    )
    dependency_manifest_path: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="Set a repository-relative manifest path when the build manifest is ambiguous.",
    )

    @field_validator("ref")
    @classmethod
    def validate_ref(cls, value: str) -> str:
        if value != value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Source reference is invalid")
        return value

    @field_validator("dependency_manifest_path")
    @classmethod
    def validate_dependency_manifest_path(cls, value: str | None) -> str | None:
        if value is not None and (
            not re.fullmatch(r"[A-Za-z0-9._/-]{1,255}", value)
            or any(part in {"", ".", ".."} for part in value.split("/"))
        ):
            raise ValueError("Dependency manifest path is invalid")
        return value


@command_handler(RequestSourcePreparationCommand)
class RequestSourcePreparationHandler:
    def __init__(
        self,
        preparations: SourcePreparationRepository,
        integrations: ConnectedRepositoryRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._preparations = preparations
        self._integrations = integrations
        self._outbox = outbox

    async def execute(self, command: RequestSourcePreparationCommand) -> SourcePreparationResult:
        repository = await self._integrations.get_repository_state(
            project_id=command.project_id, repository_id=command.repository_id
        )
        if repository is None or not repository.connected:
            raise HubApplicationError(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        active = await self._preparations.get_active(
            project_id=command.project_id, repository_id=command.repository_id
        )
        if active is not None:
            if (
                active.requested_ref != command.ref
                or active.application_module != command.application_module
                or active.dependency_manifest_path != command.dependency_manifest_path
            ):
                raise HubApplicationError(
                    "source_preparation_in_progress",
                    "A different source revision is already being prepared",
                    kind="conflict",
                )
            return _result(active)

        now = await self._preparations.current_time()
        preparation = SourcePreparation.request(
            preparation_id=uuid4(),
            project_id=command.project_id,
            repository_id=command.repository_id,
            requested_ref=command.ref,
            now=now,
            application_module=command.application_module,
            dependency_manifest_path=command.dependency_manifest_path,
        )
        if not await self._preparations.add(preparation):
            active = await self._preparations.get_active(
                project_id=command.project_id, repository_id=command.repository_id
            )
            if (
                active is None
                or active.requested_ref != command.ref
                or active.application_module != command.application_module
                or active.dependency_manifest_path != command.dependency_manifest_path
            ):
                raise HubApplicationError(
                    "source_preparation_in_progress",
                    "A different source revision is already being prepared",
                    kind="conflict",
                )
            return _result(active)
        await self._outbox.schedule(
            SourcePreparationRequested(preparation.id, preparation.generation),
            available_at=preparation.next_attempt_at,
        )
        return _result(preparation)


class GetSourcePreparationQuery(BaseModel, Query[SourcePreparationResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.source_preparations.get", resource="source_preparation"
    )

    project_id: UUID
    preparation_id: UUID


@query_handler(GetSourcePreparationQuery)
class GetSourcePreparationHandler:
    def __init__(self, preparations: SourcePreparationRepository) -> None:
        self._preparations = preparations

    async def execute(self, query: GetSourcePreparationQuery) -> SourcePreparationResult:
        preparation = await self._preparations.get(
            project_id=query.project_id, preparation_id=query.preparation_id
        )
        if preparation is None:
            raise HubApplicationError(
                "source_preparation_not_found", "Source preparation was not found", kind="not_found"
            )
        return _result(preparation)


def _result(preparation: SourcePreparation) -> SourcePreparationResult:
    inspection = preparation.result
    return SourcePreparationResult(
        preparation_id=preparation.id,
        project_id=preparation.project_id,
        repository_id=preparation.repository_id,
        requested_ref=preparation.requested_ref,
        status=preparation.status,
        generation=preparation.generation,
        attempts=preparation.attempts,
        created_at=preparation.created_at,
        completed_at=preparation.completed_at,
        failure_code=preparation.failure_code,
        inspection=(None if inspection is None else _inspection_result(inspection)),
        application_module=preparation.application_module,
        dependency_manifest_path=preparation.dependency_manifest_path,
    )


def _inspection_result(inspection: SourceInspection) -> SourceInspectionResult:
    return SourceInspectionResult(
        commit_sha=inspection.source_revision.commit_sha,
        archive_sha256=inspection.archive_sha256,
        expanded_size_bytes=inspection.expanded_size_bytes,
        application_type=inspection.application_type,
        detected_frameworks=inspection.detected_frameworks,
        dockerfile_paths=inspection.dockerfile_paths,
        dependency_manifest_paths=inspection.dependency_manifest_paths,
        ci_workflow_paths=inspection.ci_workflow_paths,
        deployment_configuration_paths=inspection.deployment_configuration_paths,
        warnings=inspection.warnings,
        path_lists_truncated=inspection.path_lists_truncated,
        manifest_scan_limited=inspection.manifest_scan_limited,
        application_module=inspection.application_module,
        dependency_manifest_path=inspection.dependency_manifest_path,
    )
