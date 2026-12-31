"""List live GitHub deployments through the authorized repository connection."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.delivery import GitHubDeploymentReference
from hub.application.interfaces.source_control import GitHubDeploymentReader, SourceControlQueries
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)


class ProviderDeploymentResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: str
    environment: str
    state: str
    ref: str
    commit_sha: str
    web_url: str | None
    created_at: datetime
    updated_at: datetime
    developers_hub: GitHubDeploymentReference | None = None


class ListProviderDeploymentsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[ProviderDeploymentResult, ...]
    has_more: bool


class ListProviderDeploymentsQuery(BaseModel, Query[ListProviderDeploymentsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.provider_deployments.list", resource="workflow"
    )

    project_id: UUID
    repository_id: UUID
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListProviderDeploymentsQuery)
class ListProviderDeploymentsHandler:
    def __init__(self, queries: SourceControlQueries, github: GitHubDeploymentReader) -> None:
        self._queries = queries
        self._github = github

    async def execute(self, query: ListProviderDeploymentsQuery) -> ListProviderDeploymentsResult:
        access = await get_repository_provider_access(
            self._queries, project_id=query.project_id, repository_id=query.repository_id
        )
        rows = await self._github.list_deployments(
            access.installation,
            access.slug,
            offset=query.offset,
            limit=query.limit + 1,
        )
        return ListProviderDeploymentsResult(
            items=tuple(
                ProviderDeploymentResult(
                    id=row.id,
                    environment=row.environment,
                    state=row.state,
                    ref=row.ref,
                    commit_sha=row.commit_sha,
                    web_url=row.web_url,
                    created_at=row.created_at,
                    updated_at=row.updated_at,
                    developers_hub=row.developers_hub,
                )
                for row in rows[: query.limit]
            ),
            has_more=len(rows) > query.limit,
        )
