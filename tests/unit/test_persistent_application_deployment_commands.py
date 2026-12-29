"""Use-case orchestration for persistent deployment and exact artifact promotion."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from hub.application.delivery.deployments.promote_application_deployment import (
    PromoteApplicationDeploymentCommand,
    PromoteApplicationDeploymentHandler,
)
from hub.application.delivery.deployments.request_persistent_application_deployment import (
    RequestPersistentApplicationDeploymentCommand,
    RequestPersistentApplicationDeploymentHandler,
)
from hub.application.interfaces.delivery import ApplicationDeploymentRequestAttempt
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentStatus,
    ApplicationEndpoint,
)
from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from identity.contracts import AuthenticatedPrincipal

NOW = datetime(2026, 12, 14, 12, tzinfo=UTC)
CONFIGURATION_SHA = "c" * 40


def configured_project():
    project_id = uuid4()
    development = Environment(
        uuid4(), project_id, EnvironmentName("development"), None, EnvironmentLifetime.PERSISTENT
    ).assign_customer_server(server_id=uuid4(), domain=EnvironmentDomain("dev.example.com"))
    production = Environment(
        uuid4(), project_id, EnvironmentName("production"), None, EnvironmentLifetime.PERSISTENT
    ).assign_customer_server(server_id=uuid4(), domain=EnvironmentDomain("api.example.com"))
    configuration = DeploymentSpecification(
        service_name="api",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=1024**3),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id=None,
    )
    build = ImageBuild.accept_customer_workflow(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=uuid4(),
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
        dockerfile_path="Dockerfile",
        build_context=".",
        service_id=uuid4(),
        service_configuration_revision=1,
        service_configuration=configuration,
    )
    started = build.start_external(generation=1, now=NOW + timedelta(seconds=1))
    running = started.record_external_workflow_run(run_id="9001")
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=build.id,
        project_id=build.project_id,
        repository_id=build.repository_id,
        source_revision=build.source_revision,
        configuration_digest=build.configuration_digest,
        architecture=build.architecture,
        registry="ghcr.io",
        image_repository="customer/api",
        digest="sha256:" + "b" * 64,
        created_at=NOW + timedelta(seconds=2),
    )
    build = running.succeed_external(artifact=artifact, now=NOW + timedelta(seconds=3))
    project = SimpleNamespace(id=project_id, environments=(development, production))
    return project, build, development, production


def ready_deployment(build: ImageBuild, environment: Environment) -> ApplicationDeployment:
    requested = ApplicationDeployment.request_customer_workflow(
        deployment_id=uuid4(), environment=environment, build=build, now=NOW + timedelta(seconds=4)
    )
    assert requested.target_id is None
    assert requested.specification.target_id is None
    started = requested.start_external(generation=1, now=NOW + timedelta(seconds=5))
    observed = started.record_external_workflow_run(run_id="9002")
    verifying = observed.record_external_endpoint(
        endpoint=ApplicationEndpoint(
            f"https://{environment.domain.value}", f"customer:{requested.id}"
        ),
        now=NOW + timedelta(seconds=6),
        next_observation_at=NOW + timedelta(seconds=15),
    )
    return verifying.verify_external_health(healthy=True, now=NOW + timedelta(seconds=7))


class ProjectRepositoryFake:
    def __init__(self, project):
        self.project = project

    async def get(self, project_id):
        return self.project if project_id == self.project.id else None


class BuildRepositoryFake:
    def __init__(self, build):
        self.build = build

    async def get(self, *, project_id, repository_id, build_id):
        if (project_id, repository_id, build_id) == (
            self.build.project_id,
            self.build.repository_id,
            self.build.id,
        ):
            return self.build
        return None

    async def get_in_project(self, *, project_id, build_id):
        if (project_id, build_id) == (self.build.project_id, self.build.id):
            return self.build
        return None


class DeploymentRepositoryFake:
    def __init__(self, source=None):
        self.source = source
        self.added = []
        self.requests = {}

    async def get(self, *, project_id, deployment_id):
        if self.source is not None and (project_id, deployment_id) == (
            self.source.project_id,
            self.source.id,
        ):
            return self.source
        return None

    async def current_time(self):
        return NOW + timedelta(seconds=10)

    async def add(self, deployment):
        self.added.append(deployment)

    async def find_idempotent_request(self, *, project_id, requester_id, kind, key):
        return self.requests.get((project_id, requester_id, kind, key))

    async def add_idempotent_request(
        self, *, deployment, requester_id, kind, key, request_fingerprint=None
    ):
        request_key = (deployment.project_id, requester_id, kind, key)
        existing = self.requests.get(request_key)
        if existing is not None:
            return existing
        self.added.append(deployment)
        attempt = ApplicationDeploymentRequestAttempt(
            deployment, False, request_fingerprint=request_fingerprint
        )
        self.requests[request_key] = attempt
        return attempt


class SchedulerFake:
    def __init__(self):
        self.scheduled = []

    async def schedule(self, message, *, available_at=None):
        self.scheduled.append(
            (UUID(message.payload["deployment_id"]), message.payload["generation"], available_at)
        )


class OnboardingRepositoryFake:
    async def get(self, *, project_id):
        return SimpleNamespace(
            project_id=project_id,
            stage=ProjectOnboardingStage.DELIVERY_CONFIGURED,
            configuration_head_commit_sha=CONFIGURATION_SHA,
        )


def test_persistent_deployment_constructs_aggregate_and_schedules_after_persistence():
    project, build, _, production = configured_project()
    deployments, scheduler = DeploymentRepositoryFake(), SchedulerFake()
    handler = RequestPersistentApplicationDeploymentHandler(
        ProjectRepositoryFake(project),
        BuildRepositoryFake(build),
        deployments,
        scheduler,
        OnboardingRepositoryFake(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    result = asyncio.run(
        handler.execute(
            RequestPersistentApplicationDeploymentCommand(
                project_id=project.id,
                build_id=build.id,
                environment_id=production.id,
                idempotency_key="persistent-deploy-1",
            )
        )
    )

    deployment = deployments.added[0]
    assert result.status is ApplicationDeploymentStatus.REQUESTED
    assert deployment.project_environment_id == production.id
    assert deployment.artifact == build.deployable_artifact
    assert scheduler.scheduled == [(deployment.id, 1, NOW + timedelta(seconds=10))]


def test_persistent_deployment_replay_does_not_schedule_a_second_execution():
    project, build, _, production = configured_project()
    deployments, scheduler = DeploymentRepositoryFake(), SchedulerFake()
    handler = RequestPersistentApplicationDeploymentHandler(
        ProjectRepositoryFake(project),
        BuildRepositoryFake(build),
        deployments,
        scheduler,
        OnboardingRepositoryFake(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )
    command = RequestPersistentApplicationDeploymentCommand(
        project_id=project.id,
        build_id=build.id,
        environment_id=production.id,
        idempotency_key="persistent-replay-1",
    )

    first = asyncio.run(handler.execute(command))
    replay = asyncio.run(handler.execute(command))

    assert first.deployment_id == replay.deployment_id
    assert not first.replayed and replay.replayed
    assert len(deployments.added) == 1
    assert len(scheduler.scheduled) == 1


def test_persistent_deployment_key_reuse_with_different_build_is_rejected():
    project, build, _, production = configured_project()
    deployments = DeploymentRepositoryFake()
    handler = RequestPersistentApplicationDeploymentHandler(
        ProjectRepositoryFake(project),
        BuildRepositoryFake(build),
        deployments,
        SchedulerFake(),
        OnboardingRepositoryFake(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )
    command = RequestPersistentApplicationDeploymentCommand(
        project_id=project.id,
        build_id=build.id,
        environment_id=production.id,
        idempotency_key="persistent-semantic-conflict",
    )
    asyncio.run(handler.execute(command))

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command.model_copy(update={"build_id": uuid4()})))

    assert failure.value.code == "idempotency_conflict"
    assert len(deployments.added) == 1


def test_persistent_deployment_requires_delivery_configuration_before_persisting():
    project, build, _, production = configured_project()
    deployments = DeploymentRepositoryFake()
    handler = RequestPersistentApplicationDeploymentHandler(
        ProjectRepositoryFake(project),
        BuildRepositoryFake(build),
        deployments,
        SchedulerFake(),
        SimpleNamespace(get=lambda **_: _not_configured()),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(
            handler.execute(
                RequestPersistentApplicationDeploymentCommand(
                    project_id=project.id,
                    build_id=build.id,
                    environment_id=production.id,
                    idempotency_key="persistent-deploy-2",
                )
            )
        )

    assert failure.value.code == "customer_delivery_not_configured"
    assert deployments.added == []


async def _not_configured():
    return SimpleNamespace(
        stage=ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
        configuration_head_commit_sha=CONFIGURATION_SHA,
    )


def test_promotion_reuses_the_ready_development_build_without_rebuilding():
    project, build, development, production = configured_project()
    source = ready_deployment(build, development)
    deployments, scheduler = DeploymentRepositoryFake(source), SchedulerFake()
    handler = PromoteApplicationDeploymentHandler(
        ProjectRepositoryFake(project),
        BuildRepositoryFake(build),
        deployments,
        scheduler,
        OnboardingRepositoryFake(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    result = asyncio.run(
        handler.execute(
            PromoteApplicationDeploymentCommand(
                project_id=project.id,
                deployment_id=source.id,
                production_environment_id=production.id,
                idempotency_key="promotion-1",
            )
        )
    )

    promoted = deployments.added[0]
    assert result.build_id == source.build_id == promoted.build_id
    assert result.deployment_id == promoted.id
    assert promoted.project_environment_id == production.id
    assert promoted.artifact == source.artifact
    assert scheduler.scheduled[0][0] == promoted.id


def test_promotion_replay_does_not_schedule_a_second_execution():
    project, build, development, production = configured_project()
    source = ready_deployment(build, development)
    deployments, scheduler = DeploymentRepositoryFake(source), SchedulerFake()
    handler = PromoteApplicationDeploymentHandler(
        ProjectRepositoryFake(project),
        BuildRepositoryFake(build),
        deployments,
        scheduler,
        OnboardingRepositoryFake(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )
    command = PromoteApplicationDeploymentCommand(
        project_id=project.id,
        deployment_id=source.id,
        production_environment_id=production.id,
        idempotency_key="promotion-replay-1",
    )

    first = asyncio.run(handler.execute(command))
    replay = asyncio.run(handler.execute(command))

    assert first.deployment_id == replay.deployment_id
    assert not first.replayed and replay.replayed
    assert len(deployments.added) == 1
    assert len(scheduler.scheduled) == 1


def test_promotion_key_reuse_with_a_different_source_is_rejected():
    project, build, development, production = configured_project()
    source = ready_deployment(build, development)
    deployments = DeploymentRepositoryFake(source)
    handler = PromoteApplicationDeploymentHandler(
        ProjectRepositoryFake(project),
        BuildRepositoryFake(build),
        deployments,
        SchedulerFake(),
        OnboardingRepositoryFake(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )
    command = PromoteApplicationDeploymentCommand(
        project_id=project.id,
        deployment_id=source.id,
        production_environment_id=production.id,
        idempotency_key="promotion-semantic-conflict",
    )
    asyncio.run(handler.execute(command))

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command.model_copy(update={"deployment_id": uuid4()})))

    assert failure.value.code == "idempotency_conflict"
    assert len(deployments.added) == 1


def test_promotion_rejects_an_unhealthy_development_candidate():
    project, build, development, production = configured_project()
    requested = ApplicationDeployment.request_customer_workflow(
        deployment_id=uuid4(), environment=development, build=build, now=NOW + timedelta(seconds=4)
    )
    started = requested.start_external(generation=1, now=NOW + timedelta(seconds=5))
    failed = started.fail_external(failure_code="deployment_failed", now=NOW + timedelta(seconds=8))
    deployments = DeploymentRepositoryFake(failed)
    handler = PromoteApplicationDeploymentHandler(
        ProjectRepositoryFake(project),
        BuildRepositoryFake(build),
        deployments,
        SchedulerFake(),
        OnboardingRepositoryFake(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(
            handler.execute(
                PromoteApplicationDeploymentCommand(
                    project_id=project.id,
                    deployment_id=failed.id,
                    production_environment_id=production.id,
                    idempotency_key="promotion-2",
                )
            )
        )

    assert failure.value.code == "deployment_not_promotable"
    assert deployments.added == []


def test_promotion_requires_active_customer_delivery_configuration():
    project, build, development, production = configured_project()
    source = ready_deployment(build, development)
    deployments, scheduler = DeploymentRepositoryFake(source), SchedulerFake()
    handler = PromoteApplicationDeploymentHandler(
        ProjectRepositoryFake(project),
        BuildRepositoryFake(build),
        deployments,
        scheduler,
        SimpleNamespace(get=lambda **_: _not_configured()),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(
            handler.execute(
                PromoteApplicationDeploymentCommand(
                    project_id=project.id,
                    deployment_id=source.id,
                    production_environment_id=production.id,
                    idempotency_key="promotion-3",
                )
            )
        )

    assert failure.value.code == "customer_delivery_not_configured"
    assert deployments.added == []
    assert scheduler.scheduled == []
