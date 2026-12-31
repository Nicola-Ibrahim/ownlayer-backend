"""Read a source preparation within its project scope."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.source_control.source_preparation import (
    SourcePreparationStatus,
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


class GetSourcePreparationResult(BaseModel):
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


class GetSourcePreparationQuery(BaseModel, Query[GetSourcePreparationResult]):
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

    async def execute(self, query: GetSourcePreparationQuery) -> GetSourcePreparationResult:
        preparation = await self._preparations.get(
            project_id=query.project_id, preparation_id=query.preparation_id
        )
        if preparation is None:
            raise HubApplicationError(
                "source_preparation_not_found", "Source preparation was not found", kind="not_found"
            )
        return GetSourcePreparationResult(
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
