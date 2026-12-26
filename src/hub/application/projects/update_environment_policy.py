"""Update the lifetime policy for one project environment definition."""

from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.resources.reader import ResourceReader
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.projects.environment import EnvironmentLifetime
from shared.mediator import AuthorizationMetadata, Command, command_handler


class EnvironmentPolicyUpdated(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    environment_id: UUID
    lifetime: Literal["ephemeral", "persistent"] = "ephemeral"
    maximum_lifetime_seconds: int | None


class UpdateEnvironmentPolicyCommand(BaseModel, Command[EnvironmentPolicyUpdated]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.update", resource="project"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    environment_id: UUID
    lifetime: Literal["ephemeral", "persistent"] = "ephemeral"
    maximum_lifetime_seconds: int | None = Field(default=None, ge=1, le=2_592_000)

    @model_validator(mode="after")
    def validate_lifetime_policy(self) -> "UpdateEnvironmentPolicyCommand":
        if self.lifetime == EnvironmentLifetime.PERSISTENT.value:
            if self.maximum_lifetime_seconds is not None:
                raise ValueError("Persistent environments cannot expire automatically")
        elif self.maximum_lifetime_seconds is None:
            object.__setattr__(self, "maximum_lifetime_seconds", 86_400)
        return self


@command_handler(UpdateEnvironmentPolicyCommand)
class UpdateEnvironmentPolicyHandler:
    def __init__(
        self,
        repository: ProjectRepository,
        instances: EnvironmentInstanceRepository,
        resources: ResourceReader,
    ) -> None:
        self.repository = repository
        self.instances = instances
        self.resources = resources

    async def execute(self, command: UpdateEnvironmentPolicyCommand) -> EnvironmentPolicyUpdated:
        project = await self.repository.get_for_update(command.project_id)
        if project is None:
            raise HubApplicationError("not_found", "Project not found", kind="not_found")
        await self.repository.lock_environment_definition(
            project_id=command.project_id,
            environment_id=command.environment_id,
        )
        current = next(
            (item for item in project.environments if item.id == command.environment_id), None
        )
        if current is None:
            raise HubApplicationError(
                "environment_not_found", "Environment not found in this project", kind="not_found"
            )
        if current.lifetime.value != command.lifetime and (
            await self.instances.has_instances_for_definition(
                project_id=project.id,
                definition_id=current.id,
            )
            or await self.resources.has_active_resources_for_environment(
                project_id=project.id,
                environment_id=current.id,
            )
        ):
            raise HubApplicationError(
                "environment_lifetime_in_use",
                "Environment lifetime cannot change while it has active instances or resources",
                kind="conflict",
            )
        try:
            updated = project.set_environment_lifetime(
                environment_id=command.environment_id,
                lifetime=EnvironmentLifetime(command.lifetime),
                maximum_lifetime_seconds=command.maximum_lifetime_seconds,
            )
        except DomainError as error:
            raise HubApplicationError(
                "environment_not_found", "Environment not found in this project", kind="not_found"
            ) from error
        if updated is not project and not await self.repository.save(updated):
            raise HubApplicationError("not_found", "Project not found", kind="not_found")
        environment = next(
            item for item in updated.environments if item.id == command.environment_id
        )
        return EnvironmentPolicyUpdated(
            project_id=updated.id,
            environment_id=environment.id,
            lifetime=environment.lifetime.value,
            maximum_lifetime_seconds=environment.maximum_lifetime_seconds,
        )
