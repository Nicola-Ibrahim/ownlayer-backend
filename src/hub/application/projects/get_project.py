from abc import ABC, abstractmethod
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.shared.errors import resource_not_found
from hub.domain.projects.project import Project
from shared.mediator import AuthorizationMetadata, Query, query_handler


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

    @classmethod
    def from_domain(cls, project: Project) -> "GetProjectResult":
        return cls(
            project_id=project.id,
            organization_id=project.organization_id,
            name=project.name.value,
            environments=tuple(
                ProjectEnvironmentResult(
                    id=environment.id,
                    name=environment.name.value,
                    lifetime=environment.lifetime.value,
                    maximum_lifetime_seconds=environment.maximum_lifetime_seconds,
                )
                for environment in project.environments
            ),
        )


class GetProjectReader(ABC):
    @abstractmethod
    async def get_project(self, project_id: UUID) -> GetProjectResult | None: ...


class GetProjectQuery(BaseModel, Query[GetProjectResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.get", resource="project"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID


@query_handler(GetProjectQuery)
class GetProjectHandler:
    def __init__(self, repository: GetProjectReader) -> None:
        self.repository = repository

    async def execute(self, query: GetProjectQuery) -> GetProjectResult:
        result = await self.repository.get_project(query.project_id)
        if result is None:
            raise resource_not_found()
        return result
