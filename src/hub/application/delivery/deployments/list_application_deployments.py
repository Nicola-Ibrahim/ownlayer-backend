"""List managed deployments in a repository."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.delivery.deployments.get_application_deployment import (
    GetApplicationDeploymentResult,
)
from hub.application.interfaces.delivery import ApplicationDeploymentRepository


class ListApplicationDeploymentsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[GetApplicationDeploymentResult, ...]
    has_more: bool


class ListApplicationDeploymentsQuery(BaseModel, Query[ListApplicationDeploymentsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.list", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    limit: int = Field(default=50, ge=1, le=100)
    after: tuple[datetime, UUID] | None = None


@query_handler(ListApplicationDeploymentsQuery)
class ListApplicationDeploymentsHandler:
    def __init__(self, reader: ApplicationDeploymentRepository) -> None:
        self._reader = reader

    async def execute(
        self, query: ListApplicationDeploymentsQuery
    ) -> ListApplicationDeploymentsResult:
        results = await self._reader.list_results(
            project_id=query.project_id,
            repository_id=query.repository_id,
            after=query.after,
            limit=query.limit + 1,
        )
        return ListApplicationDeploymentsResult(
            items=results[: query.limit], has_more=len(results) > query.limit
        )
