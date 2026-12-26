"""Provider queries."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.delivery import GitHubDeploymentReference
from hub.application.interfaces.source_control import (
    GitHubDeliveryProvider,
    SourceControlQueries,
)
from hub.application.shared.external_execution import ExternalCall
from hub.application.source_control.repositories.queries import (
    get_repository_provider_access,
)
from shared.mediator import AuthorizationMetadata, Query, external_query_handler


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


@external_query_handler(GetProviderDeploymentQuery)
class GetProviderDeploymentHandler:
    def __init__(
        self,
        integrations: SourceControlQueries,
        github: GitHubDeliveryProvider,
    ) -> None:
        self.integrations, self.github = integrations, github

    async def prepare_external(
        self, query: GetProviderDeploymentQuery
    ) -> ExternalCall[GetProviderDeploymentResult]:
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> GetProviderDeploymentResult:
            row = await github.get_deployment(access.installation, access.slug, query.deployment_id)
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

        return ExternalCall(invoke)


class ListProviderDeploymentsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[GetProviderDeploymentResult, ...]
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


@external_query_handler(ListProviderDeploymentsQuery)
class ListProviderDeploymentsHandler:
    def __init__(
        self,
        integrations: SourceControlQueries,
        github: GitHubDeliveryProvider,
    ) -> None:
        self.integrations, self.github = integrations, github

    async def prepare_external(
        self, query: ListProviderDeploymentsQuery
    ) -> ExternalCall[ListProviderDeploymentsResult]:
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> ListProviderDeploymentsResult:
            rows = await github.list_deployments(
                access.installation,
                access.slug,
                offset=query.offset,
                limit=query.limit + 1,
            )
            return ListProviderDeploymentsResult(
                items=tuple(
                    GetProviderDeploymentResult(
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

        return ExternalCall(invoke)
