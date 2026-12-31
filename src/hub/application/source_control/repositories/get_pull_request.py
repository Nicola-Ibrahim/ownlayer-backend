"""Read one pull request from an authorized GitHub repository."""

from datetime import datetime
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.source_control import GitHubRepositoryReader, SourceControlQueries
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)


class GetPullRequestResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    number: int
    title: str
    state: Literal["open", "closed"]
    head_branch: str
    head_commit_sha: str
    web_url: str
    created_at: datetime
    updated_at: datetime


class GetPullRequestQuery(BaseModel, Query[GetPullRequestResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.pull_requests.get", resource="pull_request"
    )

    project_id: UUID
    repository_id: UUID
    pull_request_number: int = Field(gt=0)


@query_handler(GetPullRequestQuery)
class GetPullRequestHandler:
    def __init__(self, queries: SourceControlQueries, github: GitHubRepositoryReader) -> None:
        self.queries, self.github = queries, github

    async def execute(self, query: GetPullRequestQuery) -> GetPullRequestResult:
        access = await get_repository_provider_access(
            self.queries, project_id=query.project_id, repository_id=query.repository_id
        )
        row = await self.github.get_pull_request(
            access.installation, access.slug, query.pull_request_number
        )
        return GetPullRequestResult(
            number=row.number,
            title=row.title,
            state=row.state,
            head_branch=row.head_branch,
            head_commit_sha=row.head_commit_sha,
            web_url=row.web_url,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
