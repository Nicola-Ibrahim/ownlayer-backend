import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from hub.application.delivery.image_builds.get_execution_context import (
    GetImageBuildExecutionContextCommand,
    GetImageBuildExecutionContextHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from ownlayer_contracts.delivery import (
    ImageBuildExecutionContextRequest,
    ImageBuildExecutionResultMessage,
    image_build_execution_result,
)


def _build() -> ImageBuild:
    target = InfrastructureTarget(
        id="builder",
        name="Image builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="WORKER_BUILD_PROVIDER",
        capacity=Capacity(2, 4000, 4_000_000_000, 10_000_000_000),
    )
    return ImageBuild.accept(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        target=target,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=datetime.now(UTC),
    )


class Builds:
    def __init__(self, build: ImageBuild | None) -> None:
        self.build = build

    async def get_for_execution_context(self, *, build_id):
        return self.build if self.build is not None and self.build.id == build_id else None


def test_execution_context_returns_only_current_accepted_build_inputs():
    build = _build()
    handler = GetImageBuildExecutionContextHandler(Builds(build))

    context = asyncio.run(
        handler.execute(
            GetImageBuildExecutionContextCommand(
                request=ImageBuildExecutionContextRequest(
                    build_id=build.id,
                    generation=build.generation,
                )
            )
        )
    )

    assert context.build_id == build.id
    assert context.project_id == build.project_id
    assert context.repository_id == build.repository_id
    assert context.version == build.version
    assert context.attempt == build.attempts
    assert context.source_commit_sha == build.source_revision.commit_sha
    assert context.configuration_digest == build.configuration_digest
    assert context.target_id == build.target_id


def test_execution_context_rejects_a_stale_generation():
    build = _build()
    handler = GetImageBuildExecutionContextHandler(Builds(build))

    with pytest.raises(HubApplicationError, match="no longer current"):
        asyncio.run(
            handler.execute(
                GetImageBuildExecutionContextCommand(
                    request=ImageBuildExecutionContextRequest(
                        build_id=build.id,
                        generation=build.generation + 1,
                    )
                )
            )
        )


def test_image_build_result_requires_fenced_identity_and_immutable_artifact():
    result = ImageBuildExecutionResultMessage(
        build_id=uuid4(),
        project_id=uuid4(),
        generation=2,
        expected_version=8,
        attempt=1,
        outcome="succeeded",
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
        image_registry="ghcr.io",
        image_repository="project/api",
        image_digest="sha256:" + "a" * 64,
        build_log="bounded output",
    )

    message = image_build_execution_result(result)

    assert message.topic == "image.build.result.v1"
    assert message.payload == {"result": result.model_dump_json()}
