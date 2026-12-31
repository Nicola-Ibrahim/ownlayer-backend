import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentRetryPolicy,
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
from hub.domain.delivery.target import ApplicationDeploymentTarget
from hub.domain.environments.instance import (
    EnvironmentDependency,
    EnvironmentInstance,
    EnvironmentInstanceStatus,
)
from hub.domain.projects.environment import Environment, EnvironmentName
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from worker.jobs.deployments.contracts import (
    ApplicationDeploymentClaim,
    ApplicationDeploymentClaimCandidate,
    ApplicationDeploymentExecutionRepository,
    ApplicationDeploymentTransitionCandidate,
    ContainerDeploymentProvider,
    DeploymentProviderFailure,
    DeploymentRuntimeEnvironment,
)
from worker.jobs.deployments.deploy import DeployApplicationJob

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)


class AllowDeploymentEffect:
    @asynccontextmanager
    async def __call__(self, _deployment_id: UUID):
        yield True


class RuntimeEnvironmentResolver:
    async def resolve(self, *, deployment, environment):
        assert environment is not None
        return DeploymentRuntimeEnvironment(
            tuple(
                (variable.name, variable.public_value)
                for variable in deployment.specification.environment
                if variable.public_value is not None
            )
        )


def requested_deployment() -> ApplicationDeployment:
    project_id, repository_id = uuid4(), uuid4()
    target = InfrastructureTarget(
        id="deployment-target",
        name="Remote workload target",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset(
            {TargetCapability.IMAGE_BUILD, TargetCapability.CONTAINER_DEPLOYMENT}
        ),
        available=True,
        configuration_reference="BACKEND_DEPLOYMENT_DOCKER_URL",
        capacity=Capacity(10, 10000, 10_000_000_000, 100_000_000_000),
    )
    deployment_target = ApplicationDeploymentTarget(
        id=target.id,
        name=target.name,
        maximum_resources=target.capacity.resources,
        maximum_cpu_millis=target.capacity.cpu_millis,
        maximum_memory_bytes=target.capacity.memory_bytes,
        maximum_storage_bytes=target.capacity.storage_bytes,
        available=target.available,
    )

    build = ImageBuild.accept(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=repository_id,
        target=target,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
    )
    build = build.start(
        generation=build.generation,
        provider_reference=f"build:{build.id}",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=2),
        now=NOW + timedelta(seconds=1),
    )
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=build.id,
        project_id=project_id,
        repository_id=repository_id,
        source_revision=build.source_revision,
        configuration_digest=build.configuration_digest,
        architecture=build.architecture,
        registry="registry.example.test",
        image_repository=f"projects/{project_id.hex}/service",
        digest="sha256:" + "b" * 64,
        created_at=NOW + timedelta(seconds=2),
    )
    build = build.succeed(
        generation=build.generation,
        claim_token=build.claim_token,
        artifact=artifact,
        now=NOW + timedelta(seconds=3),
    )
    specification = DeploymentSpecification(
        service_name="service",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=536870912),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id=target.id,
    )
    return ApplicationDeployment.request(
        deployment_id=uuid4(),
        environment_id=uuid4(),
        environment_project_id=project_id,
        build=build,
        target=deployment_target,
        specification=specification,
        now=NOW + timedelta(seconds=4),
    )


def preparing_environment(deployment: ApplicationDeployment) -> EnvironmentInstance:
    definition = Environment(uuid4(), deployment.project_id, EnvironmentName("preview"))
    environment = EnvironmentInstance.request(
        instance_id=deployment.environment_id,
        project_id=deployment.project_id,
        definition=definition,
        owner_id=uuid4(),
        source_repository_id=deployment.repository_id,
        source_revision=deployment.artifact.source_revision,
        resources=(),
        deployments=(
            EnvironmentDependency(deployment.id, deployment.project_id, deployment.environment_id),
        ),
        now=deployment.created_at,
        expires_at=deployment.created_at + timedelta(hours=4),
    )
    return environment.start_preparation(
        generation=environment.generation,
        now=deployment.created_at + timedelta(seconds=1),
    )


def test_worker_deploys_then_persists_health_verified_state():
    deployment = requested_deployment()
    environment = preparing_environment(deployment)
    token = uuid4()
    started = deployment.start(
        generation=deployment.generation,
        provider_reference=f"devhub:{deployment.id}",
        claim_token=token,
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=5),
    )
    endpoint = ApplicationEndpoint("https://preview.example.test", "route-123")
    verifying = started.record_endpoint(
        generation=started.generation,
        claim_token=token,
        endpoint=endpoint,
        now=NOW + timedelta(seconds=6),
    )
    queue = AsyncMock(spec=ApplicationDeploymentExecutionRepository)
    queue.claim_candidate.return_value = ApplicationDeploymentClaimCandidate(
        deployment, NOW + timedelta(seconds=5)
    )
    queue.persist_claim.return_value = ApplicationDeploymentClaim(started, token)
    queue.transition_candidate.side_effect = [
        ApplicationDeploymentTransitionCandidate(started, NOW + timedelta(seconds=5), environment),
        ApplicationDeploymentTransitionCandidate(started, NOW + timedelta(seconds=6), environment),
        ApplicationDeploymentTransitionCandidate(
            verifying, NOW + timedelta(seconds=7), environment
        ),
    ]
    queue.persist_transition.return_value = True
    provider = AsyncMock(spec=ContainerDeploymentProvider)
    provider.deploy.return_value = endpoint
    provider.healthy.return_value = True
    provider.retire_superseded.return_value = True

    handler = DeployApplicationJob(
        queue,
        provider,
        ApplicationDeploymentRetryPolicy(),
        AllowDeploymentEffect(),
        RuntimeEnvironmentResolver(),
    )
    processed = asyncio.run(handler.execute(deployment_id=deployment.id, generation=1))

    assert processed
    provider.deploy.assert_awaited_once_with(started, DeploymentRuntimeEnvironment(()))
    provider.healthy.assert_awaited_once_with(verifying)
    provider.retire_superseded.assert_awaited_once_with(verifying)
    completed = queue.persist_transition.await_args.kwargs["deployment"]
    assert completed.status is ApplicationDeploymentStatus.READY
    assert completed.public_endpoint == endpoint
    assert completed.claim_token is None
    updated_environment = queue.persist_transition.await_args.kwargs["environment"]
    assert updated_environment.status is EnvironmentInstanceStatus.READY
    assert updated_environment.ready_deployment_ids == frozenset({deployment.id})


def test_worker_releases_health_claim_and_schedules_retry_until_deadline():
    deployment = requested_deployment()
    token = uuid4()
    started = deployment.start(
        generation=deployment.generation,
        provider_reference=f"devhub:{deployment.id}",
        claim_token=token,
        claim_expires_at=NOW + timedelta(seconds=7),
        now=NOW + timedelta(seconds=5),
    )
    verifying = started.record_endpoint(
        generation=started.generation,
        claim_token=token,
        endpoint=ApplicationEndpoint("https://preview.example.test", "route-123"),
        now=NOW + timedelta(seconds=6),
    )
    queue = AsyncMock(spec=ApplicationDeploymentExecutionRepository)
    queue.claim_candidate.return_value = ApplicationDeploymentClaimCandidate(
        verifying, NOW + timedelta(seconds=8)
    )
    queue.persist_claim.return_value = ApplicationDeploymentClaim(
        verifying.reclaim(
            generation=verifying.generation,
            claim_token=token,
            claim_expires_at=NOW + timedelta(minutes=1),
            now=NOW + timedelta(seconds=8),
        ),
        token,
    )
    environment = preparing_environment(deployment)
    queue.transition_candidate.return_value = ApplicationDeploymentTransitionCandidate(
        queue.persist_claim.return_value.deployment, NOW + timedelta(seconds=9), environment
    )
    queue.persist_transition.return_value = True
    provider = AsyncMock(spec=ContainerDeploymentProvider)
    provider.healthy.return_value = False

    handler = DeployApplicationJob(
        queue,
        provider,
        ApplicationDeploymentRetryPolicy(),
        AllowDeploymentEffect(),
        RuntimeEnvironmentResolver(),
    )
    processed = asyncio.run(handler.execute(deployment_id=deployment.id, generation=1))

    assert processed
    persisted = queue.persist_transition.await_args.kwargs
    assert persisted["deployment"].status is ApplicationDeploymentStatus.VERIFYING
    assert persisted["deployment"].claim_token is None
    assert persisted["available_at"] == NOW + timedelta(seconds=14)


def test_deployment_logs_are_bounded_and_redact_runtime_credentials():
    deployment = requested_deployment()
    provider = AsyncMock(spec=ContainerDeploymentProvider)
    provider.logs.return_value = (
        "starting DATABASE_URL=postgres://db-user:db-password@db.internal/app "
        "api_token=private-token\n"
        '{"DB_PASSWORD":"json-secret","session_cookie":"cookie-secret"}\n' + "x" * 70_000
    )
    handler = DeployApplicationJob(
        AsyncMock(spec=ApplicationDeploymentExecutionRepository),
        provider,
        ApplicationDeploymentRetryPolicy(),
        AllowDeploymentEffect(),
        RuntimeEnvironmentResolver(),
    )

    content = asyncio.run(
        handler._safe_logs(
            deployment,
            DeploymentRuntimeEnvironment(
                (("DATABASE_URL", "postgres://db-user:db-password@db.internal/app"),)
            ),
        )
    )

    assert content is not None
    assert "db-password" not in content
    assert "private-token" not in content
    assert "json-secret" not in content
    assert "cookie-secret" not in content
    assert len(content.encode("utf-8")) <= 65_536


def test_confirmed_deployment_deletion_completes_its_environment_cleanup():
    deployment = requested_deployment().request_deletion(now=NOW + timedelta(seconds=5))
    environment = preparing_environment(deployment).request_cleanup(now=NOW + timedelta(seconds=6))
    token = uuid4()
    claimed = deployment.claim_cleanup(
        generation=deployment.generation,
        claim_token=token,
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=7),
    )
    queue = AsyncMock(spec=ApplicationDeploymentExecutionRepository)
    queue.claim_candidate.return_value = ApplicationDeploymentClaimCandidate(
        deployment, NOW + timedelta(seconds=7)
    )
    queue.persist_claim.return_value = ApplicationDeploymentClaim(claimed, token)
    queue.transition_candidate.return_value = ApplicationDeploymentTransitionCandidate(
        claimed, NOW + timedelta(seconds=8), environment
    )
    queue.persist_transition.return_value = True
    provider = AsyncMock(spec=ContainerDeploymentProvider)
    provider.delete.return_value = True

    handler = DeployApplicationJob(
        queue,
        provider,
        ApplicationDeploymentRetryPolicy(),
        AllowDeploymentEffect(),
        RuntimeEnvironmentResolver(),
    )
    processed = asyncio.run(handler.execute(deployment_id=deployment.id, generation=2))

    assert processed
    persisted = queue.persist_transition.await_args.kwargs
    assert persisted["deployment"].status is ApplicationDeploymentStatus.DELETED
    assert persisted["environment"].status is EnvironmentInstanceStatus.DELETED
    assert persisted["environment"].pending_deployment_cleanup_ids == frozenset()


def test_worker_persists_retry_generation_and_outbox_time_after_provider_failure():
    deployment = requested_deployment()
    token = uuid4()
    started = deployment.start(
        generation=deployment.generation,
        provider_reference=f"devhub:{deployment.id}",
        claim_token=token,
        claim_expires_at=NOW + timedelta(minutes=1),
        now=NOW + timedelta(seconds=5),
    )
    candidate = ApplicationDeploymentTransitionCandidate(
        started,
        NOW + timedelta(seconds=6),
        preparing_environment(deployment),
    )
    queue = AsyncMock(spec=ApplicationDeploymentExecutionRepository)
    queue.claim_candidate.return_value = ApplicationDeploymentClaimCandidate(
        deployment, NOW + timedelta(seconds=5)
    )
    queue.persist_claim.return_value = ApplicationDeploymentClaim(started, token)
    queue.transition_candidate.side_effect = [candidate, candidate]
    queue.persist_transition.return_value = True
    provider = AsyncMock(spec=ContainerDeploymentProvider)
    provider.deploy.side_effect = DeploymentProviderFailure("runtime_unavailable", retryable=True)

    handler = DeployApplicationJob(
        queue,
        provider,
        ApplicationDeploymentRetryPolicy(),
        AllowDeploymentEffect(),
        RuntimeEnvironmentResolver(),
    )
    processed = asyncio.run(handler.execute(deployment_id=deployment.id, generation=1))

    assert processed
    persisted = queue.persist_transition.await_args.kwargs
    retried = persisted["deployment"]
    assert retried.status is ApplicationDeploymentStatus.REQUESTED
    assert retried.generation == 2
    assert retried.version == started.version + 2
    assert retried.claim_token is None
    assert persisted["available_at"] == NOW + timedelta(seconds=8)
