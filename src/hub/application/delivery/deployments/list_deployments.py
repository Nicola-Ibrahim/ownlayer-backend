"""List managed deployments in a repository."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.delivery.deployments.get_deployment import ManagedDeploymentResult
from hub.application.interfaces.delivery import DeploymentRepository
from shared.mediator import AuthorizationMetadata, Query, query_handler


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
    def __init__(self, reader: DeploymentRepository) -> None:
        self._reader = reader

    async def execute(self, query: ListDeploymentsQuery) -> ListDeploymentsResult:
        results = await self._reader.list_results(
            project_id=query.project_id,
            repository_id=query.repository_id,
            after=query.after,
            limit=query.limit + 1,
        )
        return ListDeploymentsResult(
            items=results[: query.limit], has_more=len(results) > query.limit
        )
