"""Durable state transitions for customer-owned deployment workflows."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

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
from hub.domain.hosting.blueprint import FASTAPI_VPS_POSTGRESQL, HostingBlueprintParameters
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.services.active_release import ActiveServiceRelease
from worker.jobs.deployments.contracts import (
    ApplicationDeploymentTransitionCandidate,
    ExternalDeploymentObservation,
    ExternalDeploymentProviderFailure,
)
from worker.jobs.deployments.customer_workflow import (
    CustomerWorkflowApplicationDeploymentJob,
)

NOW = datetime(2026, 12, 14, 12, tzinfo=UTC)


def requested_deployment() -> ApplicationDeployment:
    project_id, repository_id, service_id = uuid4(), uuid4(), uuid4()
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
        target_id="customer-vps",
    )
    build = ImageBuild.accept_customer_workflow(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=repository_id,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
        dockerfile_path="Dockerfile",
        build_context=".",
        service_id=service_id,
        service_configuration_revision=1,
        service_configuration=configuration,
    )
    started = build.start_external(generation=1, now=NOW + timedelta(seconds=1))
    running = started.record_external_workflow_run(run_id="9001")
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=build.id,
        project_id=project_id,
        repository_id=repository_id,
        source_revision=build.source_revision,
        configuration_digest=build.configuration_digest,
        architecture=build.architecture,
        registry="ghcr.io",
        image_repository="customer/api",
        digest="sha256:" + "b" * 64,
        created_at=NOW + timedelta(seconds=2),
    )
    completed = running.succeed_external(artifact=artifact, now=NOW + timedelta(seconds=3))
    environment = Environment(
        id=uuid4(),
        project_id=project_id,
        name=EnvironmentName("production"),
        maximum_lifetime_seconds=None,
        lifetime=EnvironmentLifetime.PERSISTENT,
    ).assign_customer_server(
        server_id=uuid4(),
        domain=EnvironmentDomain("api.example.com"),
    )
    return ApplicationDeployment.request_customer_workflow(
        deployment_id=uuid4(),
        environment=environment,
        build=completed,
        now=NOW + timedelta(seconds=4),
    )


class QueueFake:
    def __init__(
        self,
        deployment: ApplicationDeployment,
        onboarding: ProjectOnboarding | None = None,
        active_release: ActiveServiceRelease | None = None,
    ):
        self.deployment = deployment
        self.onboarding = onboarding
        self.active_release = active_release
        self.service_id = (
            onboarding.parameters.service_id
            if onboarding is not None and onboarding.parameters is not None
            else uuid4()
        )
        self.observed_at = NOW + timedelta(seconds=5)
        self.scheduled: list[datetime | None] = []
        self.active_releases = []

    async def external_candidate(self, *, deployment_id, generation):
        if (
            self.deployment.id != deployment_id
            or self.deployment.generation != generation
            or self.deployment.status
            not in {
                ApplicationDeploymentStatus.REQUESTED,
                ApplicationDeploymentStatus.DEPLOYING,
                ApplicationDeploymentStatus.VERIFYING,
            }
        ):
            return None
        return ApplicationDeploymentTransitionCandidate(
            self.deployment,
            self.observed_at,
            service_id=self.service_id,
            onboarding=self.onboarding,
            active_release=self.active_release,
        )

    async def persist_external_transition(
        self, *, expected, deployment, next_observation_at, active_release=None, onboarding=None
    ):
        if self.deployment != expected.deployment:
            return False
        self.deployment = deployment
        if onboarding is not None:
            self.onboarding = onboarding
        self.scheduled.append(next_observation_at)
        if active_release is not None:
            self.active_releases.append(active_release)
        return True


class ProviderFake:
    def __init__(self, observation=None, error=None):
        self.observation = observation
        self.error = error
        self.dispatched: list[ApplicationDeployment] = []
        self.observed: list[ApplicationDeployment] = []

    async def dispatch(self, deployment):
        self.dispatched.append(deployment)
        if self.error is not None:
            raise self.error
        return "9001"

    async def observe(self, deployment):
        self.observed.append(deployment)
        if self.error is not None:
            raise self.error
        assert self.observation is not None
        return self.observation


def test_deployment_is_persisted_before_external_dispatch_and_poll_is_durable():
    requested = requested_deployment()
    queue, provider = QueueFake(requested), ProviderFake()

    processed = asyncio.run(
        CustomerWorkflowApplicationDeploymentJob(queue, provider).execute(
            deployment_id=requested.id,
            generation=requested.generation,
        )
    )

    assert processed
    assert queue.deployment.status is ApplicationDeploymentStatus.DEPLOYING
    assert queue.deployment.version == 3
    assert queue.deployment.external_workflow_run_id == "9001"
    assert queue.deployment.next_observation_at == NOW + timedelta(seconds=20)
    assert len(provider.dispatched) == 1
    assert provider.dispatched[0].external_workflow_run_id is None
    assert queue.scheduled == [queue.deployment.next_observation_at] * 2


def test_success_requires_external_run_and_verified_public_health_outcome():
    started = requested_deployment().start_external(generation=1, now=NOW + timedelta(seconds=5))
    started = started.continue_external_observation(next_observation_at=NOW + timedelta(seconds=20))
    queue = QueueFake(started)
    endpoint = ApplicationEndpoint("https://api.example.com", f"customer:{started.id}")
    provider = ProviderFake(
        ExternalDeploymentObservation.from_provider(
            run_id="9876",
            status="succeeded",
            endpoint=endpoint,
            observed_at=NOW + timedelta(seconds=10),
        )
    )

    processed = asyncio.run(
        CustomerWorkflowApplicationDeploymentJob(queue, provider).execute(
            deployment_id=started.id,
            generation=started.generation,
            version=started.version,
        )
    )

    assert processed
    assert queue.deployment.status is ApplicationDeploymentStatus.READY
    assert queue.deployment.external_workflow_run_id == "9876"
    assert queue.deployment.public_endpoint == endpoint
    assert queue.deployment.next_observation_at is None
    assert queue.scheduled == [None]
    assert len(queue.active_releases) == 1
    assert queue.active_releases[0].deployment_id == started.id


def test_delayed_older_deployment_cannot_replace_newer_active_release():
    started = requested_deployment().start_external(generation=1, now=NOW + timedelta(seconds=5))
    started = started.continue_external_observation(next_observation_at=NOW + timedelta(seconds=20))
    assert started.project_environment_id is not None
    current_release = ActiveServiceRelease(
        project_id=started.project_id,
        service_id=uuid4(),
        environment_id=started.project_environment_id,
        deployment_id=uuid4(),
        activated_at=NOW + timedelta(seconds=40),
        accepted_at=NOW + timedelta(seconds=30),
    )
    queue = QueueFake(started, active_release=current_release)
    queue.service_id = current_release.service_id
    provider = ProviderFake(
        ExternalDeploymentObservation.from_provider(
            run_id="9878",
            status="succeeded",
            endpoint=ApplicationEndpoint("https://api.example.com", f"customer:{started.id}"),
            observed_at=NOW + timedelta(seconds=50),
        )
    )

    processed = asyncio.run(
        CustomerWorkflowApplicationDeploymentJob(queue, provider).execute(
            deployment_id=started.id,
            generation=started.generation,
            version=started.version,
        )
    )

    assert processed
    assert queue.deployment.status is ApplicationDeploymentStatus.READY
    assert queue.active_releases == []


def test_verified_production_deployment_records_onboarding_completion():
    requested = requested_deployment()
    assert requested.project_environment_id is not None
    onboarding = (
        ProjectOnboarding.start(
            onboarding_id=uuid4(),
            project_id=requested.project_id,
            organization_id=uuid4(),
        )
        .select_blueprint(
            blueprint=FASTAPI_VPS_POSTGRESQL,
            parameters=HostingBlueprintParameters(
                service_id=uuid4(),
                development_environment_id=uuid4(),
                production_environment_id=requested.project_environment_id,
                development_server_id=uuid4(),
                production_server_id=uuid4(),
                development_domain="dev.example.com",
                production_domain="api.example.com",
                development_host_key_fingerprint="SHA256:" + "a" * 43,
                production_host_key_fingerprint="SHA256:" + "b" * 43,
            ),
        )
        .propose_configuration(
            pull_request_number=1,
            branch="developers-hub/config",
            pull_request_url="https://github.com/customer/api/pull/1",
            head_commit_sha="a" * 40,
        )
        .accept_merged_configuration(
            pull_request_number=1,
            branch="developers-hub/config",
            head_commit_sha="b" * 40,
            merged=True,
            approved_review_count=1,
        )
        .begin_delivery_configuration(production_reviewer_ids=(1234,))
        .complete_delivery_configuration()
    )
    started = requested.start_external(generation=1, now=NOW + timedelta(seconds=5))
    started = started.continue_external_observation(next_observation_at=NOW + timedelta(seconds=20))
    queue = QueueFake(started, onboarding=onboarding)
    provider = ProviderFake(
        ExternalDeploymentObservation.from_provider(
            run_id="9877",
            status="succeeded",
            endpoint=ApplicationEndpoint("https://api.example.com", f"customer:{started.id}"),
            observed_at=NOW + timedelta(seconds=10),
        )
    )

    processed = asyncio.run(
        CustomerWorkflowApplicationDeploymentJob(queue, provider).execute(
            deployment_id=started.id,
            generation=started.generation,
        )
    )

    assert processed
    assert queue.deployment.status is ApplicationDeploymentStatus.READY
    assert queue.onboarding is not None
    assert queue.onboarding.completed_at == queue.deployment.ready_at
    assert queue.onboarding.completion_deployment_id == queue.deployment.id


def test_terminal_provider_failure_is_persisted_without_a_public_endpoint():
    started = requested_deployment().start_external(generation=1, now=NOW + timedelta(seconds=5))
    started = started.continue_external_observation(next_observation_at=NOW + timedelta(seconds=20))
    queue = QueueFake(started)
    provider = ProviderFake(
        error=ExternalDeploymentProviderFailure("workflow_configuration_invalid", retryable=False)
    )

    processed = asyncio.run(
        CustomerWorkflowApplicationDeploymentJob(queue, provider).execute(
            deployment_id=started.id,
            generation=started.generation,
        )
    )

    assert processed
    assert queue.deployment.status is ApplicationDeploymentStatus.FAILED
    assert queue.deployment.failure_code == "workflow_configuration_invalid"
    assert queue.deployment.public_endpoint is None
    assert queue.scheduled == [None]
