import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from hub.application.delivery.image_builds.complete_execution import (
    CompleteImageBuildExecutionCommand,
    CompleteImageBuildExecutionHandler,
)
from hub.domain.delivery.image_build import ImageBuild, ImageBuildStatus
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from ownlayer_contracts.delivery import ImageBuildExecutionResultMessage

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)


def build() -> ImageBuild:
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
        now=NOW,
    )


class Builds:
    def __init__(self, value: ImageBuild) -> None:
        self.value = value
        self.saved: ImageBuild | None = None
        self.log: str | None = None

    async def get_in_project_for_update(self, *, project_id, build_id):
        if (self.value.project_id, self.value.id) == (project_id, build_id):
            return self.value
        return None

    async def current_time(self):
        return NOW + timedelta(seconds=5)

    async def save_execution_result(self, value, *, build_log):
        if value.version != self.value.version + 1:
            return False
        self.value = value
        self.saved = value
        self.log = build_log
        return True


class Environments:
    async def get_for_build(self, **_kwargs):
        return None


class Outbox:
    def __init__(self) -> None:
        self.messages = []

    async def schedule(self, message, *, available_at=None):
        self.messages.append((message, available_at))


def test_fenced_success_updates_backend_build_and_persists_bounded_log():
    accepted = build()
    builds = Builds(accepted)
    handler = CompleteImageBuildExecutionHandler(builds, Environments(), Outbox())
    message = ImageBuildExecutionResultMessage(
        build_id=accepted.id,
        project_id=accepted.project_id,
        generation=accepted.generation,
        expected_version=accepted.version,
        attempt=1,
        outcome="succeeded",
        started_at=NOW + timedelta(seconds=1),
        completed_at=NOW + timedelta(seconds=4),
        image_registry="ghcr.io",
        image_repository="project/api",
        image_digest="sha256:" + "b" * 64,
        build_log="bounded provider output",
    )

    asyncio.run(handler.execute(CompleteImageBuildExecutionCommand(message=message)))

    assert builds.saved is not None
    assert builds.saved.status is ImageBuildStatus.SUCCEEDED
    assert builds.saved.artifact is not None
    assert builds.saved.artifact.digest == message.image_digest
    assert builds.log == message.build_log


def test_delayed_result_cannot_overwrite_a_newer_build_version():
    accepted = build()
    newer = replace(accepted, version=accepted.version + 1)
    builds = Builds(newer)
    handler = CompleteImageBuildExecutionHandler(builds, Environments(), Outbox())
    message = ImageBuildExecutionResultMessage(
        build_id=accepted.id,
        project_id=accepted.project_id,
        generation=accepted.generation,
        expected_version=accepted.version,
        attempt=1,
        outcome="failed",
        started_at=NOW,
        completed_at=NOW + timedelta(seconds=2),
        failure_code="builder_unavailable",
    )

    asyncio.run(handler.execute(CompleteImageBuildExecutionCommand(message=message)))

    assert builds.saved is None
    assert builds.value == newer
