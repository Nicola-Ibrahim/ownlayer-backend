"""Read bounded output from the current managed deployment generation."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.delivery import ApplicationDeploymentRepository
from hub.application.shared.errors import HubApplicationError


class GetApplicationDeploymentLogsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    generation: int
    content: str = Field(repr=False)


class GetApplicationDeploymentLogsQuery(BaseModel, Query[GetApplicationDeploymentLogsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.get", resource="repository"
    )

    project_id: UUID
    deployment_id: UUID


@query_handler(GetApplicationDeploymentLogsQuery)
class GetApplicationDeploymentLogsHandler:
    def __init__(self, deployments: ApplicationDeploymentRepository) -> None:
        self._deployments = deployments

    async def execute(
        self, query: GetApplicationDeploymentLogsQuery
    ) -> GetApplicationDeploymentLogsResult:
        deployment = await self._deployments.get_result(
            project_id=query.project_id, deployment_id=query.deployment_id
        )
        if deployment is None:
            raise HubApplicationError(
                "deployment_not_found", "Deployment was not found", kind="not_found"
            )
        content = await self._deployments.get_logs(
            project_id=query.project_id,
            repository_id=deployment.repository_id,
            deployment_id=query.deployment_id,
        )
        return GetApplicationDeploymentLogsResult(
            deployment_id=deployment.id,
            generation=deployment.generation,
            content=content or "",
        )
