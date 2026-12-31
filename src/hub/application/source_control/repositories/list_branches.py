"""List branches from an authorized connected GitHub repository."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.source_control import GitHubRepositoryReader, SourceControlQueries
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)


class BranchResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: str
    commit_sha: str


class ListBranchesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[BranchResult, ...]
    has_more: bool


class ListBranchesQuery(BaseModel, Query[ListBranchesResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.branches.list", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListBranchesQuery)
class ListBranchesHandler:
    def __init__(self, queries: SourceControlQueries, github: GitHubRepositoryReader) -> None:
        self.queries, self.github = queries, github

    async def execute(self, query: ListBranchesQuery) -> ListBranchesResult:
        access = await get_repository_provider_access(
            self.queries, project_id=query.project_id, repository_id=query.repository_id
        )
        branches = await self.github.list_branches(
            access.installation,
            access.slug,
            offset=query.offset,
            limit=query.limit + 1,
        )
        return ListBranchesResult(
            items=tuple(
                BranchResult(name=branch.name, commit_sha=branch.commit_sha)
                for branch in branches[: query.limit]
            ),
            has_more=len(branches) > query.limit,
        )
