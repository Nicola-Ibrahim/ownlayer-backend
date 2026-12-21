"""Cancel a build that has not been claimed by a worker."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.delivery import BuildRepository
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.messages.delivery import CustomerBuildCancellationRequested
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.build import BuildExecutionStrategy, BuildStatus
from hub.domain.environments.instance import EnvironmentInstanceStatus
from shared.mediator import AuthorizationMetadata, Command, command_handler


class BuildCancelled(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    build_id: UUID
    status: BuildStatus
    generation: int


class CancelBuildCommand(BaseModel, Command[BuildCancelled]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.builds.cancel", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    build_id: UUID


@command_handler(CancelBuildCommand)
class CancelBuildHandler:
    def __init__(
        self,
        repository: BuildRepository,
        environments: EnvironmentInstanceRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._repository = repository
        self._environments = environments
        self._outbox = outbox

    async def execute(self, command: CancelBuildCommand) -> BuildCancelled:
        build = await self._repository.get(
            project_id=command.project_id,
            repository_id=command.repository_id,
            build_id=command.build_id,
        )
        if build is None:
            raise HubApplicationError("build_not_found", "Build was not found", kind="not_found")
        if build.status not in {BuildStatus.QUEUED, BuildStatus.RUNNING}:
            raise HubApplicationError(
                "build_not_active", "Only an active build can be cancelled", kind="conflict"
            )
        now = await self._repository.current_time()
        cancelled = build.cancel(generation=build.generation, now=now)
        if not await self._repository.save(cancelled):
            raise HubApplicationError(
                "build_changed", "Build state changed; retry the operation", kind="conflict"
            )
        if (
            build.execution_strategy is BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            and build.started_at is not None
        ):
            await self._outbox.schedule(
                CustomerBuildCancellationRequested(cancelled.id, cancelled.generation),
                available_at=now,
            )
        environment = await self._environments.get_for_build(
            project_id=build.project_id, build_id=build.id
        )
        if (
            environment is not None
            and environment.status
            in {
                EnvironmentInstanceStatus.REQUESTED,
                EnvironmentInstanceStatus.BUILDING,
            }
            and now < environment.expires_at
        ):
            failed_environment = environment.fail(
                generation=environment.generation,
                failure_code="build_cancelled",
                now=now,
            )
            if not await self._environments.save(failed_environment):
                raise HubApplicationError(
                    "environment_changed",
                    "Environment state changed; retry the operation",
                    kind="conflict",
                )
        return BuildCancelled(
            build_id=cancelled.id,
            status=cancelled.status,
            generation=cancelled.generation,
        )
