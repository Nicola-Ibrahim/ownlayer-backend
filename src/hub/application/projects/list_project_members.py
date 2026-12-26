from abc import ABC, abstractmethod
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from shared.mediator import AuthorizationMetadata, Query, query_handler


class ProjectMemberDetails(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    username: str
    role: str
    is_active: bool


class ListProjectMembersResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[ProjectMemberDetails, ...]
    has_more: bool


class ListProjectMembersReader(ABC):
    @abstractmethod
    async def list_project_members(
        self, *, project_id: UUID, after: UUID | None, limit: int
    ) -> ListProjectMembersResult: ...


class ListProjectMembersQuery(BaseModel, Query[ListProjectMembersResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.members.list", resource="project"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListProjectMembersQuery)
class ListProjectMembersHandler:
    def __init__(self, repository: ListProjectMembersReader) -> None:
        self.repository = repository

    async def execute(self, query: ListProjectMembersQuery) -> ListProjectMembersResult:
        return await self.repository.list_project_members(
            project_id=query.project_id,
            after=query.after,
            limit=query.limit,
        )
