from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.projects import ProjectRepository
from hub.application.shared.errors import resource_not_found


class ProjectEnvironmentResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    name: str
    lifetime: str = "ephemeral"
    maximum_lifetime_seconds: int | None
    customer_server_id: UUID | None = None
    domain: str | None = None


class GetProjectResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    organization_id: UUID
    name: str
    environments: tuple[ProjectEnvironmentResult, ...]


class GetProjectQuery(BaseModel, Query[GetProjectResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.get", resource="project"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID


@query_handler(GetProjectQuery)
class GetProjectHandler:
    def __init__(self, repository: ProjectRepository) -> None:
        self.repository = repository

    async def execute(self, query: GetProjectQuery) -> GetProjectResult:
        result = await self.repository.get_project(query.project_id)
        if result is None:
            raise resource_not_found()
        return result
