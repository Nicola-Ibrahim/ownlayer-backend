"""Read the bounded output from the current managed deployment generation.."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.delivery import DeploymentLogReader, DeploymentReader
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.deployment import DeploymentStatus
from shared.mediator import AuthorizationMetadata, Query, query_handler


class DeploymentLogsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    generation: int
    content: str = Field(repr=False)


class GetDeploymentLogsQuery(BaseModel, Query[DeploymentLogsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.get", resource="repository"
    )

    project_id: UUID
    deployment_id: UUID


@query_handler(GetDeploymentLogsQuery)
class GetDeploymentLogsHandler:
    def __init__(self, deployments: DeploymentReader, logs: DeploymentLogReader) -> None:
        self._deployments = deployments
        self._logs = logs

    async def execute(self, query: GetDeploymentLogsQuery) -> DeploymentLogsResult:
        deployment = await self._deployments.get_result(
            project_id=query.project_id,
            deployment_id=query.deployment_id,
        )
        if deployment is None:
            raise HubApplicationError(
                "deployment_not_found", "Deployment was not found", kind="not_found"
            )
        content = await self._logs.get_logs(
            project_id=query.project_id,
            repository_id=deployment.repository_id,
            deployment_id=query.deployment_id,
        )
        return DeploymentLogsResult(
            deployment_id=deployment.id,
            generation=deployment.generation,
            content=content or "",
        )


class ManagedDeploymentResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    repository_id: UUID
    environment_id: UUID
    build_id: UUID
    source_commit_sha: str
    status: DeploymentStatus
    generation: int
    attempts: int
    created_at: datetime
    started_at: datetime | None
    ready_at: datetime | None
    completed_at: datetime | None
    endpoint: str | None
    failure_code: str | None


class GetDeploymentQuery(BaseModel, Query[ManagedDeploymentResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.get", resource="repository"
    )

    project_id: UUID
    deployment_id: UUID


@query_handler(GetDeploymentQuery)
class GetDeploymentHandler:
    def __init__(self, reader: DeploymentReader) -> None:
        self._reader = reader

    async def execute(self, query: GetDeploymentQuery) -> ManagedDeploymentResult:
        result = await self._reader.get_result(
            project_id=query.project_id,
            deployment_id=query.deployment_id,
        )
        if result is None:
            raise HubApplicationError(
                "deployment_not_found", "Deployment was not found", kind="not_found"
            )
        return result


class ListDeploymentsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[ManagedDeploymentResult, ...]
    has_more: bool


class ListDeploymentsQuery(BaseModel, Query[ListDeploymentsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.list", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    limit: int = Field(default=50, ge=1, le=100)
    after: tuple[datetime, UUID] | None = None


@query_handler(ListDeploymentsQuery)
class ListDeploymentsHandler:
    def __init__(self, reader: DeploymentReader) -> None:
        self._reader = reader

    async def execute(self, query: ListDeploymentsQuery) -> ListDeploymentsResult:
        results = await self._reader.list_results(
            project_id=query.project_id,
            repository_id=query.repository_id,
            after=query.after,
            limit=query.limit + 1,
        )
        return ListDeploymentsResult(
            items=results[: query.limit],
            has_more=len(results) > query.limit,
        )
