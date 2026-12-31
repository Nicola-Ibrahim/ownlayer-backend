"""Accept a source preparation request and schedule it transactionally."""

import re
from datetime import datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.source_control import ConnectedRepositoryStore
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.source_control.source_preparation import (
    SourcePreparation,
    SourcePreparationStatus,
)
from ownlayer_contracts.source_control import (
    prepare_source,
)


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


class RequestSourcePreparationResult(BaseModel):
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


class RequestSourcePreparationCommand(BaseModel, Command[RequestSourcePreparationResult]):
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
        integrations: ConnectedRepositoryStore,
        outbox: TransactionalOutbox,
    ) -> None:
        self._preparations = preparations
        self._integrations = integrations
        self._outbox = outbox

    async def execute(
        self, command: RequestSourcePreparationCommand
    ) -> RequestSourcePreparationResult:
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
            if not _matches(active, command):
                raise _preparation_in_progress()
            return RequestSourcePreparationResult(
                preparation_id=active.id,
                project_id=active.project_id,
                repository_id=active.repository_id,
                requested_ref=active.requested_ref,
                status=active.status,
                generation=active.generation,
                attempts=active.attempts,
                created_at=active.created_at,
                completed_at=active.completed_at,
                failure_code=active.failure_code,
                inspection=(
                    None
                    if active.result is None
                    else SourceInspectionResult(
                        commit_sha=active.result.source_revision.commit_sha,
                        archive_sha256=active.result.archive_sha256,
                        expanded_size_bytes=active.result.expanded_size_bytes,
                        application_type=active.result.application_type,
                        detected_frameworks=active.result.detected_frameworks,
                        dockerfile_paths=active.result.dockerfile_paths,
                        dependency_manifest_paths=active.result.dependency_manifest_paths,
                        ci_workflow_paths=active.result.ci_workflow_paths,
                        deployment_configuration_paths=(
                            active.result.deployment_configuration_paths
                        ),
                        warnings=active.result.warnings,
                        path_lists_truncated=active.result.path_lists_truncated,
                        manifest_scan_limited=active.result.manifest_scan_limited,
                        application_module=active.result.application_module,
                        dependency_manifest_path=active.result.dependency_manifest_path,
                    )
                ),
                application_module=active.application_module,
                dependency_manifest_path=active.dependency_manifest_path,
            )

        preparation = SourcePreparation.request(
            preparation_id=uuid4(),
            project_id=command.project_id,
            repository_id=command.repository_id,
            requested_ref=command.ref,
            now=await self._preparations.current_time(),
            application_module=command.application_module,
            dependency_manifest_path=command.dependency_manifest_path,
        )
        if not await self._preparations.add(preparation):
            active = await self._preparations.get_active(
                project_id=command.project_id, repository_id=command.repository_id
            )
            if active is None or not _matches(active, command):
                raise _preparation_in_progress()
            return RequestSourcePreparationResult(
                preparation_id=active.id,
                project_id=active.project_id,
                repository_id=active.repository_id,
                requested_ref=active.requested_ref,
                status=active.status,
                generation=active.generation,
                attempts=active.attempts,
                created_at=active.created_at,
                completed_at=active.completed_at,
                failure_code=active.failure_code,
                inspection=(
                    None
                    if active.result is None
                    else SourceInspectionResult(
                        commit_sha=active.result.source_revision.commit_sha,
                        archive_sha256=active.result.archive_sha256,
                        expanded_size_bytes=active.result.expanded_size_bytes,
                        application_type=active.result.application_type,
                        detected_frameworks=active.result.detected_frameworks,
                        dockerfile_paths=active.result.dockerfile_paths,
                        dependency_manifest_paths=active.result.dependency_manifest_paths,
                        ci_workflow_paths=active.result.ci_workflow_paths,
                        deployment_configuration_paths=(
                            active.result.deployment_configuration_paths
                        ),
                        warnings=active.result.warnings,
                        path_lists_truncated=active.result.path_lists_truncated,
                        manifest_scan_limited=active.result.manifest_scan_limited,
                        application_module=active.result.application_module,
                        dependency_manifest_path=active.result.dependency_manifest_path,
                    )
                ),
                application_module=active.application_module,
                dependency_manifest_path=active.dependency_manifest_path,
            )
        await self._outbox.schedule(
            prepare_source(preparation.id, preparation.generation, preparation.project_id),
            available_at=preparation.next_attempt_at,
        )
        return RequestSourcePreparationResult(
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
            inspection=(
                None
                if preparation.result is None
                else SourceInspectionResult(
                    commit_sha=preparation.result.source_revision.commit_sha,
                    archive_sha256=preparation.result.archive_sha256,
                    expanded_size_bytes=preparation.result.expanded_size_bytes,
                    application_type=preparation.result.application_type,
                    detected_frameworks=preparation.result.detected_frameworks,
                    dockerfile_paths=preparation.result.dockerfile_paths,
                    dependency_manifest_paths=preparation.result.dependency_manifest_paths,
                    ci_workflow_paths=preparation.result.ci_workflow_paths,
                    deployment_configuration_paths=(
                        preparation.result.deployment_configuration_paths
                    ),
                    warnings=preparation.result.warnings,
                    path_lists_truncated=preparation.result.path_lists_truncated,
                    manifest_scan_limited=preparation.result.manifest_scan_limited,
                    application_module=preparation.result.application_module,
                    dependency_manifest_path=preparation.result.dependency_manifest_path,
                )
            ),
            application_module=preparation.application_module,
            dependency_manifest_path=preparation.dependency_manifest_path,
        )


def _matches(preparation: SourcePreparation, command: RequestSourcePreparationCommand) -> bool:
    return (
        preparation.requested_ref == command.ref
        and preparation.application_module == command.application_module
        and preparation.dependency_manifest_path == command.dependency_manifest_path
    )


def _preparation_in_progress() -> HubApplicationError:
    return HubApplicationError(
        "source_preparation_in_progress",
        "A different source revision is already being prepared",
        kind="conflict",
    )
