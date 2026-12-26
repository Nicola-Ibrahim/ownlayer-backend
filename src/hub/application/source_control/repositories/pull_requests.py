"""Read pull requests and immutable provider head revisions."""

from datetime import datetime
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import (
    GitHubDeliveryProvider,
    SourceControlQueries,
)
from hub.application.shared.external_execution import ExternalCall
from hub.application.source_control.repositories.queries import get_repository_provider_access
from shared.mediator import AuthorizationMetadata, Query, external_query_handler


class PullRequestResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    number: int
    title: str
    state: Literal["open", "closed"]
    head_branch: str
    head_commit_sha: str
    web_url: str
    created_at: datetime
    updated_at: datetime


class GetPullRequestQuery(BaseModel, Query[PullRequestResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.pull_requests.get", resource="pull_request"
    )

    project_id: UUID
    repository_id: UUID
    pull_request_number: int = Field(gt=0)


@external_query_handler(GetPullRequestQuery)
class GetPullRequestHandler:
    def __init__(self, integrations: SourceControlQueries, github: GitHubDeliveryProvider) -> None:
        self.integrations, self.github = integrations, github

    async def prepare_external(self, query: GetPullRequestQuery) -> ExternalCall[PullRequestResult]:
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> PullRequestResult:
            row = await github.get_pull_request(
                access.installation, access.slug, query.pull_request_number
            )
            return PullRequestResult(
                number=row.number,
                title=row.title,
                state=row.state,
                head_branch=row.head_branch,
                head_commit_sha=row.head_commit_sha,
                web_url=row.web_url,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )

        return ExternalCall(invoke)


class ListPullRequestsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[PullRequestResult, ...]
    has_more: bool


class ListPullRequestsQuery(BaseModel, Query[ListPullRequestsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.pull_requests.list", resource="pull_request"
    )

    project_id: UUID
    repository_id: UUID
    state: Literal["open", "closed", "all"] = "open"
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


@external_query_handler(ListPullRequestsQuery)
class ListPullRequestsHandler:
    def __init__(self, integrations: SourceControlQueries, github: GitHubDeliveryProvider) -> None:
        self.integrations, self.github = integrations, github

    async def prepare_external(
        self, query: ListPullRequestsQuery
    ) -> ExternalCall[ListPullRequestsResult]:
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> ListPullRequestsResult:
            rows = await github.list_pull_requests(
                access.installation,
                access.slug,
                query.state,
                offset=query.offset,
                limit=query.limit + 1,
            )
            return ListPullRequestsResult(
                items=tuple(
                    PullRequestResult(
                        number=row.number,
                        title=row.title,
                        state=row.state,
                        head_branch=row.head_branch,
                        head_commit_sha=row.head_commit_sha,
                        web_url=row.web_url,
                        created_at=row.created_at,
                        updated_at=row.updated_at,
                    )
                    for row in rows[: query.limit]
                ),
                has_more=len(rows) > query.limit,
            )

        return ExternalCall(invoke)
