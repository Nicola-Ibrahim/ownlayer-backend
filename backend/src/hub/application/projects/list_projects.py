from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.projects import ProjectRepository
from hub.application.projects.get_project import GetProjectResult
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class ListProjectsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[GetProjectResult, ...]
    has_more: bool


class ListProjectsQuery(BaseModel, Query[ListProjectsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.list", resource="project"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListProjectsQuery)
class ListProjectsHandler:
    def __init__(self, repository: ProjectRepository, principal: AuthenticatedPrincipal) -> None:
        self.repository, self.principal = repository, principal

    async def execute(self, query: ListProjectsQuery) -> ListProjectsResult:
        return await self.repository.list_projects(
            self.principal.user_id, after=query.after, limit=query.limit
        )
