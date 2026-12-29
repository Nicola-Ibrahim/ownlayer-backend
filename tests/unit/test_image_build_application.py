import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from hub.application.delivery.image_builds.get_image_build import (
    GetImageBuildHandler,
    GetImageBuildQuery,
)
from hub.application.delivery.image_builds.request_image_build import (
    RequestImageBuildCommand,
    RequestImageBuildHandler,
)
from hub.application.interfaces.delivery import ImageBuildRequestAttempt
from hub.application.interfaces.source_control import GitHubInstallation, RepositoryProviderContext
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.image_build import ImageBuildCapacity, ImageBuildStatus
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.errors import DomainError
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    InfrastructureTargetUnavailable,
    TargetCapability,
)
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from identity.contracts import AuthenticatedPrincipal

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)


def build_target(
    capabilities=frozenset({TargetCapability.IMAGE_BUILD}), *, available: bool = True
) -> InfrastructureTarget:
    return InfrastructureTarget(
        id="isolated-builder",
        name="Isolated builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=capabilities,
        available=available,
        configuration_reference="BACKEND_BUILD_DOCKER_URL",
        capacity=Capacity(5, 8000, 8_000_000_000, 50_000_000_000),
    )


class BuildRepositoryFake:
    def __init__(self, active_builds: int = 0) -> None:
        self.added = []
        self.active_builds = active_builds
        self.requests = {}
        self.race_replay_after_capacity = False
        self.idempotency_lookups = 0

    async def current_time(self):
        return NOW

    async def lock_build_capacity(self, *, target_id, capacity):
        return ImageBuildCapacity(
            active_builds=self.active_builds,
            maximum_builds=capacity.resources,
        )

    async def add(self, build):
        self.added.append(build)

    async def find_idempotent_request(self, *, project_id, requester_id, key):
        attempt = self.requests.get((project_id, requester_id, key))
        if self.race_replay_after_capacity:
            self.idempotency_lookups += 1
            if self.idempotency_lookups == 1:
                return None
        return attempt

    async def add_idempotent_request(self, *, build, requester_id, key):
        scope = (build.project_id, requester_id, key)
        existing = self.requests.get(scope)
        if existing is not None:
            return existing
        self.added.append(build)
        attempt = ImageBuildRequestAttempt(build, False)
        self.requests[scope] = ImageBuildRequestAttempt(build, True)
        return attempt

    async def get(self, **_kwargs):
        return None

    async def get_in_project(self, *, project_id, build_id):
        return next(
            (
                build
                for build in self.added
                if build.project_id == project_id and build.id == build_id
            ),
            None,
        )

    async def save(self, _build):
        return True


class SourceControlStateFake:
    async def get_repository_state(self, *, project_id, repository_id):
        self.connector_id = uuid4()
        return ConnectedRepository(
            id=repository_id,
            project_id=project_id,
            connection_id=self.connector_id,
            provider=SourceControlProvider.GITHUB,
            provider_repository_id="123",
            slug=RepositorySlug("owner/repository"),
            web_url="https://github.com/owner/repository",
            default_branch="main",
        )

    async def get_source_control_connection(self, *, project_id, connector_id):
        return SourceControlConnection(
            connector_id,
            project_id,
            SourceControlProvider.GITHUB,
            "owner",
            uuid4(),
            installation_id=456,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
        )

    async def get_installation(self, *, project_id, connector_id):
        return GitHubInstallation(installation_id=456)

    async def get_repository_provider_context(self, *, project_id, repository_id):
        self.scope = (project_id, repository_id)
        return RepositoryProviderContext(
            repository_slug="owner/repository",
            repository_connected=True,
            connector_connected=True,
            installation_id=456,
        )


class BuildTaskSchedulerFake:
    def __init__(self, repository: BuildRepositoryFake) -> None:
        self.repository = repository
        self.scheduled = []

    async def schedule(self, message, *, available_at=None):
        assert self.repository.added[-1].id == UUID(message.payload["build_id"])
        self.scheduled.append(
            (UUID(message.payload["build_id"]), message.payload["generation"], available_at)
        )


class ServiceRepositoryFake:
    def __init__(self, service=None) -> None:
        self.service = service

    async def get_for_update(self, *, project_id, service_id):
        if (
            self.service is not None
            and self.service.project_id == project_id
            and self.service.id == service_id
        ):
            return self.service
        return None


def command(**overrides) -> RequestImageBuildCommand:
    values = {
        "project_id": uuid4(),
        "repository_id": uuid4(),
        "source_commit_sha": "a" * 40,
        "idempotency_key": "build-request-1",
    }
    values.update(overrides)
    return RequestImageBuildCommand(**values)


def handler(target: InfrastructureTarget, *, active_builds: int = 0, service=None):
    repository = BuildRepositoryFake(active_builds)
    scheduler = BuildTaskSchedulerFake(repository)
    return (
        RequestImageBuildHandler(
            repository,
            SourceControlStateFake(),
            ServiceRepositoryFake(service),
            scheduler,
            ApprovedResourceCatalog(targets=(target,)),
            target.id,
            AuthenticatedPrincipal(uuid4(), uuid4()),
        ),
        repository,
        scheduler,
    )


def test_request_build_persists_pinned_commit_then_schedules_same_generation():
    request_handler, repository, scheduler = handler(build_target())
    request = command(
        dockerfile_path="service/Dockerfile",
        build_context="service",
        architecture="linux_arm64",
    )

    result = asyncio.run(request_handler.execute(request))

    assert result.status is ImageBuildStatus.QUEUED
    assert result.source_commit_sha == "a" * 40
    assert len(repository.added) == 1
    build = repository.added[0]
    assert build.dockerfile_path == "service/Dockerfile"
    assert build.build_context == "service"
    assert build.configuration_digest != "a" * 64


def test_repeated_build_request_replays_existing_build_without_scheduling_again():
    request_handler, repository, scheduler = handler(build_target())
    request = command()

    first = asyncio.run(request_handler.execute(request))
    replay = asyncio.run(request_handler.execute(request))

    assert first.build_id == replay.build_id
    assert not first.replayed
    assert replay.replayed
    assert len(repository.added) == 1
    assert len(scheduler.scheduled) == 1


def test_concurrent_build_replay_is_found_before_a_full_capacity_rejection():
    request_handler, repository, scheduler = handler(build_target())
    request = command()
    first = asyncio.run(request_handler.execute(request))

    repository.active_builds = 5
    repository.race_replay_after_capacity = True
    replay = asyncio.run(request_handler.execute(request))

    assert replay.build_id == first.build_id
    assert replay.replayed
    assert len(repository.added) == 1
    assert len(scheduler.scheduled) == 1


def test_build_idempotency_key_rejects_a_different_payload():
    request_handler, repository, scheduler = handler(build_target())
    original = command()
    asyncio.run(request_handler.execute(original))
    conflicting = original.model_copy(update={"source_commit_sha": "b" * 40})

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(request_handler.execute(conflicting))

    assert failure.value.code == "idempotency_conflict"
    assert len(repository.added) == 1
    assert len(scheduler.scheduled) == 1


def test_request_build_pins_service_revision_and_uses_its_build_paths():
    project_id, repository_id, service_id = uuid4(), uuid4(), uuid4()
    specification = DeploymentSpecification(
        service_name="api",
        dockerfile="backend/Dockerfile",
        build_context="backend",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=1024),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id="isolated-builder",
    )
    service = Service(service_id, project_id, repository_id, 3, specification)
    request_handler, repository, scheduler = handler(build_target(), service=service)

    accepted = asyncio.run(
        request_handler.execute(
            command(
                project_id=project_id,
                repository_id=repository_id,
                service_id=service_id,
                dockerfile_path="ignored/Dockerfile",
                build_context="ignored",
            )
        )
    )

    build = repository.added[0]
    assert accepted.service_id == service_id
    assert accepted.service_configuration_revision == 3
    assert accepted.execution_strategy.value == "customer_github_actions"
    result = asyncio.run(
        GetImageBuildHandler(repository).execute(
            GetImageBuildQuery(project_id=project_id, build_id=build.id)
        )
    )
    assert result.service_id == service_id
    assert result.service_configuration_revision == 3
    assert result.execution_strategy.value == "customer_github_actions"
    assert result.external_workflow_run_id is None
    assert build.dockerfile_path == "backend/Dockerfile"
    assert build.build_context == "backend"
    assert build.service_configuration == specification
    assert scheduler.scheduled == [(build.id, 1, NOW)]


def test_request_build_rejects_unsafe_paths_before_persistence():
    request_handler, repository, scheduler = handler(build_target())

    with pytest.raises(DomainError, match="safe repository-relative"):
        asyncio.run(request_handler.execute(command(dockerfile_path="../Dockerfile")))

    assert repository.added == []
    assert scheduler.scheduled == []


def test_request_build_rejects_target_without_image_build_capability():
    request_handler, repository, scheduler = handler(
        build_target(frozenset({TargetCapability.POSTGRES_DATABASE}))
    )

    with pytest.raises(InfrastructureTargetUnavailable):
        asyncio.run(request_handler.execute(command()))

    assert repository.added == []
    assert scheduler.scheduled == []


def test_request_build_obeys_locked_target_concurrency_capacity():
    target = build_target()
    request_handler, repository, scheduler = handler(
        target,
        active_builds=target.capacity.resources,
    )

    with pytest.raises(DomainError, match="capacity is exhausted"):
        asyncio.run(request_handler.execute(command()))

    assert repository.added == []
    assert scheduler.scheduled == []
