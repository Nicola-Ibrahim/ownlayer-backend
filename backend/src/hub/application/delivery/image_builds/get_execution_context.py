"""Resolve immutable Backend-approved inputs for one Worker image build."""

from typing import ClassVar, Literal, cast

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import ImageBuildRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.image_build import ImageBuildStatus
from ownlayer_contracts.delivery import (
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
)


class GetImageBuildExecutionContextCommand(BaseModel, Command[ImageBuildExecutionContext]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.builds.execution_context", mode="internal"
    )

    request: ImageBuildExecutionContextRequest


@command_handler(GetImageBuildExecutionContextCommand)
class GetImageBuildExecutionContextHandler:
    def __init__(self, builds: ImageBuildRepository) -> None:
        self._builds = builds

    async def execute(
        self, command: GetImageBuildExecutionContextCommand
    ) -> ImageBuildExecutionContext:
        request = command.request
        build = await self._builds.get_for_execution_context(build_id=request.build_id)
        if build is None:
            raise HubApplicationError(
                "image_build_not_found", "Build was not found", kind="not_found"
            )
        if build.generation != request.generation or build.status not in {
            ImageBuildStatus.QUEUED,
            ImageBuildStatus.RUNNING,
            ImageBuildStatus.CANCELLED,
        }:
            raise HubApplicationError(
                "image_build_execution_stale",
                "Build execution is no longer current",
                kind="conflict",
            )
        configuration = build.service_configuration
        return ImageBuildExecutionContext(
            build_id=build.id,
            project_id=build.project_id,
            repository_id=build.repository_id,
            generation=build.generation,
            version=build.version,
            attempt=build.attempts,
            status=cast(Literal["queued", "running", "cancelled"], build.status.value),
            source_commit_sha=build.source_revision.commit_sha,
            configuration_digest=build.configuration_digest,
            architecture=cast(Literal["linux_amd64", "linux_arm64"], build.architecture),
            dockerfile_path=build.dockerfile_path,
            build_context=build.build_context,
            target_id=build.target_id,
            execution_strategy=build.execution_strategy.value,
            service_id=build.service_id,
            service_configuration_revision=build.service_configuration_revision,
            service_name=None if configuration is None else configuration.service_name,
            started_at=build.started_at,
            completed_at=build.completed_at,
        )
