"""Add a persistent or ephemeral environment definition to a project."""

from typing import Any, ClassVar, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.projects import ProjectRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.projects.environment import Environment, EnvironmentLifetime, EnvironmentName


class ProjectEnvironmentCreated(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    environment_id: UUID
    name: str
    lifetime: Literal["ephemeral", "persistent"]
    maximum_lifetime_seconds: int | None


class CreateProjectEnvironmentCommand(BaseModel, Command[ProjectEnvironmentCreated]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.update", resource="project"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    name: str = Field(min_length=1, max_length=64)
    lifetime: Literal["ephemeral", "persistent"] = "ephemeral"
    maximum_lifetime_seconds: int | None = Field(default=None, ge=1, le=2_592_000)

    @model_validator(mode="before")
    @classmethod
    def default_ephemeral_lifetime(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        if (
            data.get("lifetime", EnvironmentLifetime.EPHEMERAL.value)
            == (EnvironmentLifetime.EPHEMERAL.value)
            and data.get("maximum_lifetime_seconds") is None
        ):
            return {**data, "maximum_lifetime_seconds": 86_400}
        return data

    @model_validator(mode="after")
    def validate_lifetime_policy(self) -> CreateProjectEnvironmentCommand:
        if (
            self.lifetime == EnvironmentLifetime.PERSISTENT.value
            and self.maximum_lifetime_seconds is not None
        ):
            raise ValueError("Persistent environments cannot expire automatically")
        return self


@command_handler(CreateProjectEnvironmentCommand)
class CreateProjectEnvironmentHandler:
    def __init__(self, projects: ProjectRepository) -> None:
        self._projects = projects

    async def execute(self, command: CreateProjectEnvironmentCommand) -> ProjectEnvironmentCreated:
        try:
            name = EnvironmentName(command.name)
        except DomainError as error:
            raise HubApplicationError(
                "invalid_environment_name", "Environment name is invalid", kind="invalid"
            ) from error

        project = await self._projects.get_for_update(command.project_id)
        if project is None:
            raise HubApplicationError("project_not_found", "Project not found", kind="not_found")
        lifetime = EnvironmentLifetime(command.lifetime)
        environment = Environment(
            id=uuid4(),
            project_id=project.id,
            name=name,
            lifetime=lifetime,
            maximum_lifetime_seconds=command.maximum_lifetime_seconds,
        )
        try:
            updated = project.add_environment(environment)
        except DomainError as error:
            if error.code == "environment_name_conflict":
                raise HubApplicationError(
                    error.code,
                    "An environment with this name already exists in the project",
                    kind="conflict",
                ) from error
            raise HubApplicationError(
                "invalid_environment", "Environment cannot be added to this project", kind="invalid"
            ) from error
        if not await self._projects.save(updated):
            raise HubApplicationError("project_not_found", "Project not found", kind="not_found")
        return ProjectEnvironmentCreated(
            project_id=project.id,
            environment_id=environment.id,
            name=environment.name.value,
            lifetime=environment.lifetime.value,
            maximum_lifetime_seconds=environment.maximum_lifetime_seconds,
        )
