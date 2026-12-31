"""Read a live GitHub deployment through the authorized repository connection."""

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


class GetProviderDeploymentResult(BaseModel):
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


class GetProviderDeploymentQuery(BaseModel, Query[GetProviderDeploymentResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.provider_deployments.get", resource="workflow"
    )

    project_id: UUID
    repository_id: UUID
    deployment_id: str = Field(pattern=r"^[0-9]{1,20}$")


@query_handler(GetProviderDeploymentQuery)
class GetProviderDeploymentHandler:
    def __init__(self, queries: SourceControlQueries, github: GitHubDeploymentReader) -> None:
        self._queries = queries
        self._github = github

    async def execute(self, query: GetProviderDeploymentQuery) -> GetProviderDeploymentResult:
        access = await get_repository_provider_access(
            self._queries, project_id=query.project_id, repository_id=query.repository_id
        )
        row = await self._github.get_deployment(
            access.installation, access.slug, query.deployment_id
        )
        return GetProviderDeploymentResult(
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
