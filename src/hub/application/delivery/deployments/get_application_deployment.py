"""Read a managed deployment within its project scope."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.delivery import ApplicationDeploymentRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import ApplicationDeploymentStatus


class GetApplicationDeploymentResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    repository_id: UUID
    environment_id: UUID
    build_id: UUID
    source_commit_sha: str
    status: ApplicationDeploymentStatus
    generation: int
    attempts: int
    created_at: datetime
    started_at: datetime | None
    ready_at: datetime | None
    completed_at: datetime | None
    endpoint: str | None
    failure_code: str | None


class GetApplicationDeploymentQuery(BaseModel, Query[GetApplicationDeploymentResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.get", resource="repository"
    )

    project_id: UUID
    deployment_id: UUID


@query_handler(GetApplicationDeploymentQuery)
class GetApplicationDeploymentHandler:
    def __init__(self, reader: ApplicationDeploymentRepository) -> None:
        self._reader = reader

    async def execute(self, query: GetApplicationDeploymentQuery) -> GetApplicationDeploymentResult:
        result = await self._reader.get_result(
            project_id=query.project_id, deployment_id=query.deployment_id
        )
        if result is None:
            raise HubApplicationError(
                "deployment_not_found", "Deployment was not found", kind="not_found"
            )
        return result
