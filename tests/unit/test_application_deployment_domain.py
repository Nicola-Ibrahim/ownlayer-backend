from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentExecutionStrategy,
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
    RuntimeVariable,
    SecretReference,
)
from hub.domain.errors import DomainError, TransitionViolation
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    InfrastructureTargetUnavailable,
    TargetCapability,
)
from hub.infra.persistence.delivery.mapping import (
    application_deployment_from_row,
    application_deployment_row_from_state,
)

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)


def test_deployment_retry_policy_rejects_malformed_decision_facts():
    policy = ApplicationDeploymentRetryPolicy()

    assert policy.permits(attempts=1, retryable=True)
    assert not policy.permits(attempts=3, retryable=True)
    assert not policy.permits(attempts=1, retryable=False)
    for attempts, retryable in ((True, True), (-1, True), (1.5, True), (1, 1)):
        with pytest.raises(DomainError, match="retry decision inputs"):
            policy.permits(attempts=attempts, retryable=retryable)


def build():
    accepted = ImageBuild.accept(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        target=InfrastructureTarget(
            id="isolated-builder",
            name="Isolated builder",
            provider=InfrastructureProvider.DOCKER,
            capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
            available=True,
            configuration_reference="BACKEND_BUILD_TARGET",
            capacity=Capacity(5, 8000, 8_000_000_000, 50_000_000_000),
        ),
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
    )
    started = accepted.start(
        generation=1,
        provider_reference="build-123",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=10),
        now=NOW + timedelta(seconds=1),
    )
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=accepted.id,
        project_id=accepted.project_id,
        repository_id=accepted.repository_id,
        source_revision=accepted.source_revision,
        configuration_digest=accepted.configuration_digest,
        architecture=accepted.architecture,
        registry="ghcr.io",
        image_repository="team/service",
        digest="sha256:" + "c" * 64,
        created_at=NOW + timedelta(seconds=2),
    )
    return started.succeed(
        generation=1,
        claim_token=started.claim_token,
        artifact=artifact,
        now=NOW + timedelta(seconds=3),
    )


def target(capabilities=frozenset({TargetCapability.CONTAINER_DEPLOYMENT}), *, available=True):
    return InfrastructureTarget(
        id="remote",
        name="Approved execution target",
        provider=InfrastructureProvider.DOCKER,
        capabilities=capabilities,
        available=available,
        configuration_reference="BACKEND_BUILD_TARGET",
        capacity=Capacity(10, 10000, 10737418240, 107374182400),
    )


def specification():
    return DeploymentSpecification(
        service_name="service",
        dockerfile="services/api/Dockerfile",
        build_context="services/api",
        port=8000,
        health_check=ApplicationHealthCheck("/health/ready"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=536870912),
        dependencies=(),
        environment=(
            RuntimeVariable(name="APP_MODE", public_value="preview"),
            RuntimeVariable(name="DATABASE_URL", secret_reference=SecretReference(uuid4())),
        ),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id="remote",
    )


def requested_deployment() -> ApplicationDeployment:
    completed_build = build()
    return ApplicationDeployment.request(
        deployment_id=uuid4(),
        environment_id=uuid4(),
        environment_project_id=completed_build.project_id,
        build=completed_build,
        target=target(),
        specification=specification(),
        now=NOW + timedelta(seconds=4),
    )


def start_deployment(
    deployment: ApplicationDeployment, *, reference: str, now: datetime
) -> ApplicationDeployment:
    return deployment.start(
        generation=deployment.generation,
        provider_reference=reference,
        claim_token=uuid4(),
        claim_expires_at=now + timedelta(minutes=5),
        now=now,
    )


def claim_cleanup(deployment: ApplicationDeployment, *, now: datetime) -> ApplicationDeployment:
    return deployment.claim_cleanup(
        generation=deployment.generation,
        claim_token=uuid4(),
        claim_expires_at=now + timedelta(minutes=5),
        now=now,
    )


def test_deployment_requires_successful_build_project_environment_and_runtime_target():
    completed_build = build()
    with pytest.raises(DomainError, match="environment must belong"):
        ApplicationDeployment.request(
            deployment_id=uuid4(),
            environment_id=uuid4(),
            environment_project_id=uuid4(),
            build=completed_build,
            target=target(),
            specification=specification(),
            now=NOW + timedelta(seconds=4),
        )

    with pytest.raises(InfrastructureTargetUnavailable):
        ApplicationDeployment.request(
            deployment_id=uuid4(),
            environment_id=uuid4(),
            environment_project_id=completed_build.project_id,
            build=completed_build,
            target=target(frozenset()),
            specification=specification(),
            now=NOW + timedelta(seconds=4),
        )

    failed_build = ImageBuild.accept(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        target=InfrastructureTarget(
            id="isolated-builder",
            name="Isolated builder",
            provider=InfrastructureProvider.DOCKER,
            capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
            available=True,
            configuration_reference="BACKEND_BUILD_TARGET",
            capacity=Capacity(5, 8000, 8_000_000_000, 50_000_000_000),
        ),
        source_revision=SourceRevision("d" * 40),
        architecture="linux_amd64",
        now=NOW,
    ).start(
        generation=1,
        provider_reference="build-2",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=10),
        now=NOW + timedelta(seconds=1),
    )
    failed_build = failed_build.fail(
        generation=1,
        claim_token=failed_build.claim_token,
        failure_code="image_build_failed",
        now=NOW + timedelta(seconds=2),
    )
    with pytest.raises(DomainError, match="successful build"):
        ApplicationDeployment.request(
            deployment_id=uuid4(),
            environment_id=uuid4(),
            environment_project_id=failed_build.project_id,
            build=failed_build,
            target=target(),
            specification=specification(),
            now=NOW + timedelta(seconds=4),
        )


def test_deployment_exposes_endpoint_only_after_health_verification():
    deployment = requested_deployment()
    started = start_deployment(
        deployment, reference="deployment-123", now=NOW + timedelta(seconds=5)
    )
    endpoint = ApplicationEndpoint("https://service.preview.example.test", "route-123")
    verifying = started.record_endpoint(
        generation=1,
        claim_token=started.claim_token,
        endpoint=endpoint,
        now=NOW + timedelta(seconds=6),
    )

    assert verifying.public_endpoint is None
    with pytest.raises(DomainError, match="predates endpoint discovery"):
        verifying.verify_health(
            generation=1,
            claim_token=verifying.claim_token,
            healthy=True,
            now=NOW + timedelta(seconds=5, milliseconds=500),
        )
    ready = verifying.verify_health(
        generation=1,
        claim_token=verifying.claim_token,
        healthy=True,
        now=NOW + timedelta(seconds=7),
    )
    assert ready.status is ApplicationDeploymentStatus.READY
    assert ready.public_endpoint == endpoint


def test_deployment_worker_claim_fences_expired_and_recovered_workers():
    started_at = NOW + timedelta(seconds=5)
    started = start_deployment(requested_deployment(), reference="deployment-claim", now=started_at)
    expired_at = started.claim_expires_at + timedelta(microseconds=1)
    replacement_token = uuid4()
    recovered = started.reclaim(
        generation=started.generation,
        claim_token=replacement_token,
        claim_expires_at=expired_at + timedelta(minutes=5),
        now=expired_at,
    )

    with pytest.raises(TransitionViolation, match="missing, stale, or expired"):
        started.record_endpoint(
            generation=started.generation,
            claim_token=started.claim_token,
            endpoint=ApplicationEndpoint("https://service.preview.example.test", "route-old"),
            now=expired_at,
        )
    endpoint = ApplicationEndpoint("https://service.preview.example.test", "route-new")
    verifying = recovered.record_endpoint(
        generation=recovered.generation,
        claim_token=replacement_token,
        endpoint=endpoint,
        now=expired_at + timedelta(seconds=1),
    )
    ready = verifying.verify_health(
        generation=verifying.generation,
        claim_token=replacement_token,
        healthy=True,
        now=expired_at + timedelta(seconds=2),
    )
    assert ready.public_endpoint == endpoint
    assert ready.claim_token is None
    assert ready.claim_expires_at is None


def test_deployment_claim_can_be_renewed_and_released_for_health_retry():
    started = start_deployment(
        requested_deployment(),
        reference="deployment-renew",
        now=NOW + timedelta(seconds=5),
    )
    extended = started.renew_claim(
        generation=started.generation,
        claim_token=started.claim_token,
        claim_expires_at=started.claim_expires_at + timedelta(minutes=1),
        now=NOW + timedelta(seconds=6),
    )
    verifying = extended.record_endpoint(
        generation=extended.generation,
        claim_token=extended.claim_token,
        endpoint=ApplicationEndpoint("https://service.preview.example.test", "route"),
        now=NOW + timedelta(seconds=7),
    )
    released = verifying.release_claim(
        generation=verifying.generation,
        claim_token=verifying.claim_token,
        now=NOW + timedelta(seconds=8),
    )
    assert released.status is ApplicationDeploymentStatus.VERIFYING
    assert released.claim_token is None
    assert released.version == verifying.version + 1


def test_failed_health_check_hides_endpoint_and_retry_fences_late_provider_results():
    started = start_deployment(
        requested_deployment(), reference="deployment-123", now=NOW + timedelta(seconds=5)
    )
    verifying = started.record_endpoint(
        generation=1,
        claim_token=started.claim_token,
        endpoint=ApplicationEndpoint("https://service.preview.example.test", "route-123"),
        now=NOW + timedelta(seconds=6),
    )
    failed = verifying.verify_health(
        generation=1,
        claim_token=verifying.claim_token,
        healthy=False,
        now=NOW + timedelta(seconds=7),
    )
    retried = failed.retry(now=NOW + timedelta(seconds=8), max_attempts=2)

    assert failed.failure_code == "health_check_failed"
    assert failed.public_endpoint is None
    assert retried.generation == 2
    with pytest.raises(TransitionViolation, match="stale generation"):
        retried.record_endpoint(
            generation=1,
            claim_token=uuid4(),
            endpoint=ApplicationEndpoint("https://late.preview.example.test", "late"),
            now=NOW + timedelta(seconds=9),
        )


def test_cancellation_and_deletion_withdraw_routes_and_require_confirmed_absence():
    deployment = start_deployment(
        requested_deployment(), reference="deployment-123", now=NOW + timedelta(seconds=5)
    )
    cancelled = deployment.cancel(generation=1, now=NOW + timedelta(seconds=6))
    assert cancelled.status is ApplicationDeploymentStatus.CANCELLED
    assert cancelled.generation == 2

    started = start_deployment(
        requested_deployment(), reference="deployment-456", now=NOW + timedelta(seconds=5)
    )
    ready = started.record_endpoint(
        generation=1,
        claim_token=started.claim_token,
        endpoint=ApplicationEndpoint("https://service.preview.example.test", "route-456"),
        now=NOW + timedelta(seconds=6),
    ).verify_health(
        generation=1,
        claim_token=started.claim_token,
        healthy=True,
        now=NOW + timedelta(seconds=7),
    )
    deleting = claim_cleanup(
        ready.request_deletion(now=NOW + timedelta(seconds=8)),
        now=NOW + timedelta(seconds=8, milliseconds=1),
    )
    assert deleting.public_endpoint is None
    assert (
        deleting.confirm_deleted(
            generation=deleting.generation,
            claim_token=deleting.claim_token,
            provider_absent=False,
            now=NOW + timedelta(seconds=9),
        )
        == deleting
    )
    deleted = deleting.confirm_deleted(
        generation=deleting.generation,
        claim_token=deleting.claim_token,
        provider_absent=True,
        now=NOW + timedelta(seconds=10),
    )
    assert deleted.status is ApplicationDeploymentStatus.DELETED


def test_deployment_endpoint_requires_https_and_health_observation_is_boolean():
    with pytest.raises(DomainError, match="HTTPS"):
        ApplicationEndpoint("http://service.preview.example.test", "route")
    for invalid_url in (
        "https://999.999.999.999",
        "https://service.preview.example.test:99999",
        "https://service.preview.example.test:",
        "https://user@service.preview.example.test",
        "https://service.preview.example.test/%ZZ",
        "https://service.preview.example.test/path#fragment",
        "https://service.preview.example.test/path%0dheader",
    ):
        with pytest.raises(DomainError):
            ApplicationEndpoint(invalid_url, "route")
    assert ApplicationEndpoint("https://[2001:db8::1]:8443", "route").url == (
        "https://[2001:db8::1]:8443"
    )
    started = start_deployment(
        requested_deployment(), reference="deployment-123", now=NOW + timedelta(seconds=5)
    )
    verifying = started.record_endpoint(
        generation=1,
        claim_token=started.claim_token,
        endpoint=ApplicationEndpoint("https://service.preview.example.test", "route"),
        now=NOW + timedelta(seconds=6),
    )
    with pytest.raises(DomainError, match="health observation must be confirmed"):
        verifying.verify_health(
            generation=1,
            claim_token=verifying.claim_token,
            healthy=1,
            now=NOW + timedelta(seconds=7),
        )


def test_deployment_terminal_failure_requires_consistent_provider_execution_facts():
    requested = requested_deployment()
    with pytest.raises(DomainError, match="provider execution reference and start time"):
        replace(
            requested,
            status=ApplicationDeploymentStatus.FAILED,
            completed_at=NOW + timedelta(seconds=5),
            failure_code="provider_failed",
            provider_reference="orphaned-execution",
        )


def test_deployment_persistence_mapping_roundtrips_specification_and_endpoint():
    requested = requested_deployment()
    started = start_deployment(
        requested, reference="deployment-789", now=NOW + timedelta(seconds=5)
    )
    ready = started.record_endpoint(
        generation=1,
        claim_token=started.claim_token,
        endpoint=ApplicationEndpoint("https://service.preview.example.test", "route-789"),
        now=NOW + timedelta(seconds=6),
    ).verify_health(
        generation=1,
        claim_token=started.claim_token,
        healthy=True,
        now=NOW + timedelta(seconds=7),
    )

    restored = application_deployment_from_row(application_deployment_row_from_state(ready))

    assert restored == ready
    assert restored.specification.environment == ready.specification.environment


def _successful_customer_build(project_id):
    specification = DeploymentSpecification(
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
    accepted = ImageBuild.accept_customer_workflow(
        build_id=uuid4(),
        project_id=project_id,
        repository_id=uuid4(),
        source_revision=SourceRevision("d" * 40),
        architecture="linux_amd64",
        now=NOW,
        dockerfile_path="Dockerfile",
        build_context=".",
        service_id=uuid4(),
        service_configuration_revision=1,
        service_configuration=specification,
    )
    started = accepted.start_external(generation=1, now=NOW + timedelta(seconds=1))
    observed = started.record_external_workflow_run(run_id="9001")
    artifact = OciImageArtifact(
        id=uuid4(),
        build_id=accepted.id,
        project_id=accepted.project_id,
        repository_id=accepted.repository_id,
        source_revision=accepted.source_revision,
        configuration_digest=accepted.configuration_digest,
        architecture=accepted.architecture,
        registry="ghcr.io",
        image_repository="customer/api",
        digest="sha256:" + "e" * 64,
        created_at=NOW + timedelta(seconds=2),
    )
    return observed.succeed_external(artifact=artifact, now=NOW + timedelta(seconds=3))


def test_customer_workflow_persistent_deployment_tracks_external_run_and_health():
    project_id = uuid4()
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
    requested = ApplicationDeployment.request_customer_workflow(
        deployment_id=uuid4(),
        environment=environment,
        build=_successful_customer_build(project_id),
        now=NOW + timedelta(seconds=4),
    )
    assert (
        requested.execution_strategy
        is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
    )
    assert requested.environment_id is None
    assert requested.project_environment_id == environment.id
    assert (
        application_deployment_from_row(application_deployment_row_from_state(requested))
        == requested
    )

    started = requested.start_external(generation=1, now=NOW + timedelta(seconds=5))
    observed = started.record_external_workflow_run(run_id="9002")
    with pytest.raises(TransitionViolation, match="already recorded"):
        observed.record_external_workflow_run(run_id="9003")
    verifying = observed.record_external_endpoint(
        endpoint=ApplicationEndpoint(
            "https://api.example.com",
            f"release-{requested.id.hex}",
        ),
        now=NOW + timedelta(seconds=10),
        next_observation_at=NOW + timedelta(seconds=15),
    )
    ready = verifying.verify_external_health(healthy=True, now=NOW + timedelta(seconds=20))

    assert ready.status is ApplicationDeploymentStatus.READY
    assert ready.public_endpoint is not None
    assert ready.external_workflow_run_id == "9002"
    assert ready.claim_token is None
    assert ready.next_observation_at is None
    assert application_deployment_from_row(application_deployment_row_from_state(ready)) == ready


def test_customer_workflow_failure_and_retry_keep_persistent_release_separate_from_cleanup():
    project_id = uuid4()
    environment = Environment(
        uuid4(), project_id, EnvironmentName("development"), None, EnvironmentLifetime.PERSISTENT
    ).assign_customer_server(
        server_id=uuid4(),
        domain=EnvironmentDomain("dev.example.com"),
    )
    requested = ApplicationDeployment.request_customer_workflow(
        deployment_id=uuid4(),
        environment=environment,
        build=_successful_customer_build(project_id),
        now=NOW + timedelta(seconds=4),
    )
    started = requested.start_external(generation=1, now=NOW + timedelta(seconds=5))
    failed = started.fail_external(
        failure_code="workflow_failed",
        now=NOW + timedelta(seconds=10),
    )
    retried = failed.retry(now=NOW + timedelta(seconds=11), max_attempts=3)

    assert failed.status is ApplicationDeploymentStatus.FAILED
    assert (
        retried.execution_strategy is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
    )
    assert retried.project_environment_id == environment.id
    assert retried.external_workflow_run_id is None
    assert retried.next_observation_at is None
    with pytest.raises(TransitionViolation, match="explicit destructive operation"):
        failed.request_deletion(now=NOW + timedelta(seconds=12))
