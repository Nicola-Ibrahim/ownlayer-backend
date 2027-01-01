"""Apply a fenced Worker image build result to Backend-owned business state."""

from typing import ClassVar
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import ImageBuildRepository
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuildStatus
from hub.domain.environments.instance import EnvironmentInstanceStatus
from hub.domain.errors import DomainError
from ownlayer_contracts.delivery import (
    ImageBuildExecutionResultMessage,
    preview_deploy,
)


class ImageBuildExecutionApplied(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    applied: bool


class CompleteImageBuildExecutionCommand(BaseModel, Command[ImageBuildExecutionApplied]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.builds.execution.complete", mode="internal"
    )

    message: ImageBuildExecutionResultMessage


@command_handler(CompleteImageBuildExecutionCommand)
class CompleteImageBuildExecutionHandler:
    def __init__(
        self,
        builds: ImageBuildRepository,
        environments: EnvironmentInstanceRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._builds = builds
        self._environments = environments
        self._outbox = outbox

    async def execute(
        self, command: CompleteImageBuildExecutionCommand
    ) -> ImageBuildExecutionApplied:
        message = command.message
        build = await self._builds.get_in_project_for_update(
            project_id=message.project_id,
            build_id=message.build_id,
        )
        if build is None:
            raise HubApplicationError(
                "image_build_not_found", "Build was not found", kind="not_found"
            )
        if build.generation != message.generation:
            return ImageBuildExecutionApplied(applied=False)
        if build.status in {
            ImageBuildStatus.SUCCEEDED,
            ImageBuildStatus.FAILED,
            ImageBuildStatus.CANCELLED,
        }:
            return ImageBuildExecutionApplied(applied=False)
        if build.version != message.expected_version:
            return ImageBuildExecutionApplied(applied=False)

        now = await self._builds.current_time()
        artifact = None
        if message.outcome == "succeeded":
            assert message.image_registry is not None
            assert message.image_repository is not None
            assert message.image_digest is not None
            artifact = OciImageArtifact(
                id=uuid5(
                    NAMESPACE_URL,
                    f"ownlayer:image-build-artifact:{build.id}:{build.generation}",
                ),
                build_id=build.id,
                project_id=build.project_id,
                repository_id=build.repository_id,
                source_revision=build.source_revision,
                configuration_digest=build.configuration_digest,
                architecture=build.architecture,
                registry=message.image_registry,
                image_repository=message.image_repository,
                digest=message.image_digest,
                created_at=message.completed_at,
            )
        try:
            completed = build.apply_worker_result(
                generation=message.generation,
                expected_version=message.expected_version,
                attempt=message.attempt,
                outcome=message.outcome,
                started_at=message.started_at,
                completed_at=message.completed_at,
                artifact=artifact,
                failure_code=message.failure_code,
            )
        except DomainError as error:
            raise HubApplicationError(
                "image_build_result_invalid", "Build result is incompatible", kind="invalid"
            ) from error

        if not await self._builds.save_execution_result(completed, build_log=message.build_log):
            raise HubApplicationError(
                "image_build_result_stale", "Build result is no longer current", kind="conflict"
            )

        environment = await self._environments.get_for_build(
            project_id=build.project_id,
            build_id=build.id,
        )
        if environment is None or environment.status not in {
            EnvironmentInstanceStatus.REQUESTED,
            EnvironmentInstanceStatus.BUILDING,
            EnvironmentInstanceStatus.PREPARING,
        }:
            return ImageBuildExecutionApplied(applied=True)
        if now >= environment.expires_at:
            updated_environment = environment.expire(now=now)
        elif message.outcome == "succeeded":
            updated_environment = environment.confirm_build_ready(build_id=build.id, now=now)
        else:
            assert message.failure_code is not None
            updated_environment = environment.fail(
                generation=environment.generation,
                failure_code=message.failure_code,
                now=now,
            )
        if not await self._environments.save(updated_environment):
            raise HubApplicationError(
                "environment_result_stale",
                "Environment changed during build completion",
                kind="conflict",
            )
        if updated_environment.preview_deployment_is_ready:
            await self._outbox.schedule(
                preview_deploy(updated_environment.project_id, updated_environment.id, build.id),
                available_at=now,
            )
        return ImageBuildExecutionApplied(applied=True)
