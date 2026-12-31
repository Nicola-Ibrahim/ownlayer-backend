"""List pull requests from an authorized GitHub repository."""

from datetime import datetime
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.source_control import GitHubRepositoryReader, SourceControlQueries
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)


class ListedPullRequestResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    number: int
    title: str
    state: Literal["open", "closed"]
    head_branch: str
    head_commit_sha: str
    web_url: str
    created_at: datetime
    updated_at: datetime


class ListPullRequestsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[ListedPullRequestResult, ...]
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


@query_handler(ListPullRequestsQuery)
class ListPullRequestsHandler:
    def __init__(self, queries: SourceControlQueries, github: GitHubRepositoryReader) -> None:
        self.queries, self.github = queries, github

    async def execute(self, query: ListPullRequestsQuery) -> ListPullRequestsResult:
        access = await get_repository_provider_access(
            self.queries, project_id=query.project_id, repository_id=query.repository_id
        )
        rows = await self.github.list_pull_requests(
            access.installation,
            access.slug,
            query.state,
            offset=query.offset,
            limit=query.limit + 1,
        )
        return ListPullRequestsResult(
            items=tuple(
                ListedPullRequestResult(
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
