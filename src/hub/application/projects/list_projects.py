from abc import ABC, abstractmethod
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.projects.get_project import GetProjectResult
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Query, query_handler


class ListProjectsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[GetProjectResult, ...]
    has_more: bool


class ListProjectsReader(ABC):
    @abstractmethod
    async def list_projects(
        self, user_id: UUID, *, after: UUID | None, limit: int
    ) -> ListProjectsResult: ...


class ListProjectsQuery(BaseModel, Query[ListProjectsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.list", resource="project"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListProjectsQuery)
class ListProjectsHandler:
    def __init__(self, repository: ListProjectsReader, principal: AuthenticatedPrincipal) -> None:
        self.repository, self.principal = repository, principal

    async def execute(self, query: ListProjectsQuery) -> ListProjectsResult:
        return await self.repository.list_projects(
            self.principal.user_id, after=query.after, limit=query.limit
        )
