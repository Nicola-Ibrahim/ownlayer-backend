"""Register an approved project and its environments."""

from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.resources import ResourceRepository
from hub.application.projects.get_project import GetProjectResult, ProjectEnvironmentResult
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import ProjectQuotaConfiguration
from shared.mediator import AuthorizationMetadata, Command, command_handler


class RegisterProjectCommand(BaseModel, Command[GetProjectResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.create", resource="project", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    name: str
    environments: tuple[str, ...]


@command_handler(RegisterProjectCommand)
class RegisterProjectHandler:
    def __init__(
        self,
        repository: ProjectRepository,
        resources: ResourceRepository,
        quota_policy: ProjectQuotaConfiguration,
    ) -> None:
        self.repository, self.resources = repository, resources
        self.quota_policy = quota_policy

    async def execute(self, command: RegisterProjectCommand) -> GetProjectResult:
        try:
            name = ProjectName(command.name)
            environment_names = Project.validate_environment_names(command.environments)
        except DomainError as error:
            raise HubApplicationError(
                "invalid_registration", "Invalid project registration", kind="invalid"
            ) from error

        current = await self.repository.get_by_name(command.organization_id, name.value)
        if current is None:
            project = Project.register(
                project_id=uuid4(),
                organization_id=command.organization_id,
                name=name,
                environment_names=environment_names,
                environment_ids=tuple(uuid4() for _ in environment_names),
            )
            try:
                await self.repository.add(project)
            except HubApplicationError as error:
                if error.code != "project_exists":
                    raise
                current = await self.repository.get_by_name(command.organization_id, name.value)
                if current is None:
                    raise HubApplicationError(
                        "project_registration_conflict",
                        "Project registration changed concurrently",
                        kind="conflict",
                    ) from error
                if {item.name for item in current.environments} != set(environment_names):
                    raise HubApplicationError(
                        "project_registration_conflict",
                        "Project already exists with different environments",
                        kind="conflict",
                    ) from error
                project = current
        else:
            if current.name != name or {item.name for item in current.environments} != set(
                environment_names
            ):
                raise HubApplicationError(
                    "project_registration_conflict",
                    "Project already exists with different environments",
                    kind="conflict",
                )
            project = current
        await self.resources.initialize_project_quota(
            project.id, self.quota_policy.default_capacity
        )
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
