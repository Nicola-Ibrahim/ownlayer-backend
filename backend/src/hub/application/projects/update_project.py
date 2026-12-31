from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.projects import ProjectRepository
from hub.application.projects.get_project import GetProjectResult, ProjectEnvironmentResult
from hub.application.shared.errors import resource_not_found
from hub.domain.projects.project import ProjectName


class UpdateProjectCommand(BaseModel, Command[GetProjectResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.update", resource="project"
    )

    project_id: UUID
    name: str = Field(min_length=1, max_length=100)


@command_handler(UpdateProjectCommand)
class UpdateProjectHandler:
    def __init__(self, repository: ProjectRepository) -> None:
        self.repository = repository

    async def execute(self, command: UpdateProjectCommand) -> GetProjectResult:
        current = await self.repository.get_for_update(command.project_id)
        if current is None:
            raise resource_not_found()
        project = current.rename(ProjectName(command.name))
        if not await self.repository.save(project):
            raise resource_not_found()
        return GetProjectResult(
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
