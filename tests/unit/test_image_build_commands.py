import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from hub.application.delivery.image_builds.cancel_image_build import (
    CancelImageBuildCommand,
    CancelImageBuildHandler,
)
from hub.application.delivery.image_builds.retry_image_build import (
    RetryImageBuildCommand,
    RetryImageBuildHandler,
)
from hub.application.interfaces.delivery import (
    ImageBuildRepository,
    ImageBuildRequestAttempt,
    ImageBuildRetryAttempt,
)
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.image_build import (
    ImageBuild,
    ImageBuildCapacity,
    ImageBuildRetryPolicy,
    ImageBuildStatus,
)
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.environments.instance import EnvironmentInstance, EnvironmentInstanceStatus
from hub.domain.projects.environment import Environment, EnvironmentName
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from identity.contracts import AuthenticatedPrincipal

NOW = datetime(2026, 12, 11, tzinfo=UTC)


def build_target() -> InfrastructureTarget:
    return InfrastructureTarget(
        id="isolated-builder",
        name="Isolated builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="BACKEND_BUILD_TARGET",
        capacity=Capacity(2, 4000, 4_000_000_000, 10_000_000_000),
    )


def accepted_build() -> ImageBuild:
    return ImageBuild.accept(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        target=build_target(),
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
    )


class BuildRepositoryFake(ImageBuildRepository):
    def __init__(self, build: ImageBuild) -> None:
        self.build = build
        self.saved = None
        self.retry_requests = {}

    async def get_logs(self, *, project_id, repository_id, build_id):
        return None

    async def current_time(self):
        return NOW + timedelta(seconds=10)

    async def lock_build_capacity(self, *, target_id, capacity):
        return ImageBuildCapacity(active_builds=0, maximum_builds=capacity.resources)

    async def get(self, *, project_id, repository_id, build_id):
        if (
            self.build.id == build_id
            and self.build.project_id == project_id
            and self.build.repository_id == repository_id
        ):
            return self.build
        return None

    async def get_in_project(self, *, project_id, build_id):
        if self.build.id == build_id and self.build.project_id == project_id:
            return self.build
        return None

    async def get_in_project_for_update(self, *, project_id, build_id):
        return await self.get_in_project(project_id=project_id, build_id=build_id)

    async def list(self, *, project_id, repository_id, after, limit):
        return ()

    async def add(self, build):
        self.build = build

    async def find_idempotent_request(self, *, project_id, requester_id, key):
        return None

    async def add_idempotent_request(self, *, build, requester_id, key):
        return ImageBuildRequestAttempt(build, False)

    async def find_retry_request(self, *, project_id, build_id, requester_id, key):
        return self.retry_requests.get((project_id, build_id, requester_id, key))

    async def save_retry_request(self, *, build, requester_id, key):
        request_key = (build.project_id, build.id, requester_id, key)
        existing = self.retry_requests.get(request_key)
        if existing is not None:
            return existing
        if self.build.version + 1 != build.version:
            return None
        self.build = build
        self.saved = build
        attempt = ImageBuildRetryAttempt(build.generation, False)
        self.retry_requests[request_key] = attempt
        return attempt

    async def save(self, build):
        if self.build.version + 1 != build.version:
            return False
        self.build = build
        self.saved = build
        return True


class SchedulerFake:
    def __init__(self) -> None:
        self.scheduled = []
        self.cancellations = []

    async def schedule(self, message, *, available_at=None):
        self.scheduled.append(
            (UUID(message.payload["build_id"]), message.payload["generation"], available_at)
        )

    async def schedule_external_cancellation(self, build_id, generation, *, available_at):
        self.cancellations.append((build_id, generation, available_at))


class EnvironmentRepositoryFake:
    def __init__(self, environment=None) -> None:
        self.environment = environment

    async def get_for_build(self, **_kwargs):
        return self.environment

    async def save(self, environment):
        self.environment = environment
        return True


def command(build: ImageBuild):
    return {
        "project_id": build.project_id,
        "build_id": build.id,
    }


def test_cancel_build_cancels_only_queued_work():
    build = accepted_build()
    repository = BuildRepositoryFake(build)
    result = asyncio.run(
        CancelImageBuildHandler(repository, EnvironmentRepositoryFake(), SchedulerFake()).execute(
            CancelImageBuildCommand(**command(build))
        )
    )

    assert result.status is ImageBuildStatus.CANCELLED
    assert repository.saved is not None
    assert repository.saved.status is ImageBuildStatus.CANCELLED


def test_cancel_build_revokes_running_provider_claim():
    build = accepted_build().start(
        generation=1,
        provider_reference="remote-build",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=1),
    )
    repository = BuildRepositoryFake(build)

    result = asyncio.run(
        CancelImageBuildHandler(repository, EnvironmentRepositoryFake(), SchedulerFake()).execute(
            CancelImageBuildCommand(**command(build))
        )
    )

    assert result.status is ImageBuildStatus.CANCELLED
    assert repository.saved is not None
    assert repository.saved.claim_token is None


def test_cancel_build_fails_its_active_preview_environment():
    build = accepted_build().start(
        generation=1,
        provider_reference="remote-build",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=1),
    )
    environment = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=build.project_id,
        definition=Environment(uuid4(), build.project_id, EnvironmentName("preview"), 3600),
        owner_id=uuid4(),
        source_repository_id=build.repository_id,
        source_revision=build.source_revision,
        build_id=build.id,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(minutes=30),
    ).start_build(generation=1, now=NOW + timedelta(seconds=1))
    repository = BuildRepositoryFake(build)
    environments = EnvironmentRepositoryFake(environment)

    asyncio.run(
        CancelImageBuildHandler(repository, environments, SchedulerFake()).execute(
            CancelImageBuildCommand(**command(build))
        )
    )

    assert environments.environment.status is EnvironmentInstanceStatus.FAILED
    assert environments.environment.failure_code == "build_cancelled"


def test_retry_build_persists_and_schedules_the_next_fenced_generation():
    running = accepted_build().start(
        generation=1,
        provider_reference="remote-build",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=1),
    )
    failed = running.fail(
        generation=1,
        claim_token=running.claim_token,
        failure_code="builder_unavailable",
        now=NOW + timedelta(seconds=2),
    )
    repository = BuildRepositoryFake(failed)
    scheduler = SchedulerFake()
    result = asyncio.run(
        RetryImageBuildHandler(
            repository,
            EnvironmentRepositoryFake(),
            scheduler,
            ApprovedResourceCatalog(targets=(build_target(),)),
            ImageBuildRetryPolicy(),
            AuthenticatedPrincipal(uuid4(), uuid4()),
        ).execute(RetryImageBuildCommand(**command(failed), idempotency_key="retry-1"))
    )

    assert result.status is ImageBuildStatus.QUEUED
    assert result.generation == 2
    assert repository.saved is not None
    assert repository.saved.generation == 2
    assert scheduler.scheduled == [(failed.id, 2, NOW + timedelta(seconds=10))]


def test_retry_build_replays_the_same_accepted_generation_without_scheduling_again():
    running = accepted_build().start(
        generation=1,
        provider_reference="remote-build",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=1),
    )
    failed = running.fail(
        generation=1,
        claim_token=running.claim_token,
        failure_code="builder_unavailable",
        now=NOW + timedelta(seconds=2),
    )
    repository = BuildRepositoryFake(failed)
    scheduler = SchedulerFake()
    handler = RetryImageBuildHandler(
        repository,
        EnvironmentRepositoryFake(),
        scheduler,
        ApprovedResourceCatalog(targets=(build_target(),)),
        ImageBuildRetryPolicy(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )
    retry_command = RetryImageBuildCommand(**command(failed), idempotency_key="retry-1")

    first = asyncio.run(handler.execute(retry_command))
    replayed = asyncio.run(handler.execute(retry_command))

    assert first.generation == replayed.generation == 2
    assert not first.replayed
    assert replayed.replayed
    assert scheduler.scheduled == [(failed.id, 2, NOW + timedelta(seconds=10))]


def test_retry_build_reopens_matching_failed_preview_environment_atomically():
    build = accepted_build()
    running = build.start(
        generation=1,
        provider_reference="remote-build",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=1),
    )
    failed = running.fail(
        generation=1,
        claim_token=running.claim_token,
        failure_code="builder_unavailable",
        now=NOW + timedelta(seconds=2),
    )
    definition = Environment(uuid4(), build.project_id, EnvironmentName("preview"), 3600)
    environment = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=build.project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=build.repository_id,
        source_revision=build.source_revision,
        build_id=build.id,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(minutes=30),
    ).fail(
        generation=1,
        failure_code="builder_unavailable",
        now=NOW + timedelta(seconds=2),
    )
    repository = BuildRepositoryFake(failed)
    environments = EnvironmentRepositoryFake(environment)
    scheduler = SchedulerFake()

    result = asyncio.run(
        RetryImageBuildHandler(
            repository,
            environments,
            scheduler,
            ApprovedResourceCatalog(targets=(build_target(),)),
            ImageBuildRetryPolicy(),
            AuthenticatedPrincipal(uuid4(), uuid4()),
        ).execute(RetryImageBuildCommand(**command(failed), idempotency_key="retry-1"))
    )

    assert result.generation == 2
    assert environments.environment.status is EnvironmentInstanceStatus.REQUESTED
    assert environments.environment.failure_code is None
    assert scheduler.scheduled == [(failed.id, 2, NOW + timedelta(seconds=10))]


def test_retry_build_does_not_reopen_an_environment_failed_for_another_reason():
    build = accepted_build()
    running = build.start(
        generation=1,
        provider_reference="remote-build",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=1),
    )
    failed = running.fail(
        generation=1,
        claim_token=running.claim_token,
        failure_code="builder_unavailable",
        now=NOW + timedelta(seconds=2),
    )
    definition = Environment(uuid4(), build.project_id, EnvironmentName("preview"), 3600)
    environment = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=build.project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=build.repository_id,
        source_revision=build.source_revision,
        build_id=build.id,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(minutes=30),
    ).fail(
        generation=1,
        failure_code="resource_provider_unavailable",
        now=NOW + timedelta(seconds=2),
    )
    repository = BuildRepositoryFake(failed)
    environments = EnvironmentRepositoryFake(environment)
    scheduler = SchedulerFake()

    with pytest.raises(HubApplicationError, match="preview environment"):
        asyncio.run(
            RetryImageBuildHandler(
                repository,
                environments,
                scheduler,
                ApprovedResourceCatalog(targets=(build_target(),)),
                ImageBuildRetryPolicy(),
                AuthenticatedPrincipal(uuid4(), uuid4()),
            ).execute(RetryImageBuildCommand(**command(failed), idempotency_key="retry-1"))
        )

    assert repository.saved is None
    assert environments.environment is environment
    assert scheduler.scheduled == []


def test_retry_build_rejects_another_project():
    failed = accepted_build().start(
        generation=1,
        provider_reference="remote-build",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=1),
    )
    failed = failed.fail(
        generation=1,
        claim_token=failed.claim_token,
        failure_code="builder_unavailable",
        now=NOW + timedelta(seconds=2),
    )
    repository = BuildRepositoryFake(failed)
    scheduler = SchedulerFake()
    data = command(failed)
    data["project_id"] = uuid4()

    with pytest.raises(HubApplicationError, match="Build was not found"):
        asyncio.run(
            RetryImageBuildHandler(
                repository,
                EnvironmentRepositoryFake(),
                scheduler,
                ApprovedResourceCatalog(targets=(build_target(),)),
                ImageBuildRetryPolicy(),
                AuthenticatedPrincipal(uuid4(), uuid4()),
            ).execute(RetryImageBuildCommand(**data, idempotency_key="retry-1"))
        )

    assert scheduler.scheduled == []
