"""List local Ownlayer access assignments for a repository."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.source_control import SourceControlQueries
from hub.application.shared.errors import HubApplicationError


class RepositoryMemberResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    role: str


class ListRepositoryMembersResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[RepositoryMemberResult, ...]
    has_more: bool


class ListRepositoryMembersQuery(BaseModel, Query[ListRepositoryMembersResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repository_access.list", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListRepositoryMembersQuery)
class ListRepositoryMembersHandler:
    def __init__(self, repository: SourceControlQueries) -> None:
        self.repository = repository

    async def execute(self, query: ListRepositoryMembersQuery) -> ListRepositoryMembersResult:
        result = await self.repository.list_repository_members(
            project_id=query.project_id,
            repository_id=query.repository_id,
            after=query.after,
            limit=query.limit,
        )
        if result is None:
            raise HubApplicationError(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        return result
