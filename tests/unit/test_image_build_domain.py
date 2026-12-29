from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import (
    ImageBuild,
    ImageBuildExecutionStrategy,
    ImageBuildRetryPolicy,
    ImageBuildStatus,
    image_build_configuration_digest,
)
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.errors import DomainError, TransitionViolation
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    InfrastructureTargetUnavailable,
    TargetCapability,
)
from hub.infra.persistence.delivery.mapping import image_build_from_row, image_build_row_from_state

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)
REVISION = SourceRevision("a" * 40)


def build_target(
    capabilities=frozenset({TargetCapability.IMAGE_BUILD}), *, available: bool = True
) -> InfrastructureTarget:
    return InfrastructureTarget(
        id="isolated-builder",
        name="Isolated builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=capabilities,
        available=available,
        configuration_reference="BACKEND_BUILD_TARGET",
        capacity=Capacity(5, 8000, 8_000_000_000, 50_000_000_000),
    )


def build() -> ImageBuild:
    return ImageBuild.accept(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        target=build_target(),
        source_revision=REVISION,
        architecture="linux_amd64",
        now=NOW,
    )


def test_build_requires_an_available_image_build_target():
    with pytest.raises(InfrastructureTargetUnavailable):
        ImageBuild.accept(
            build_id=uuid4(),
            project_id=uuid4(),
            repository_id=uuid4(),
            target=build_target(frozenset()),
            source_revision=REVISION,
            architecture="linux_amd64",
            now=NOW,
        )


@pytest.mark.parametrize(
    "path", ["Dockerfile\nRUN unsafe", "Dockerfile:alt", "context/../Dockerfile"]
)
def test_build_configuration_rejects_noncanonical_repository_paths(path: str) -> None:
    with pytest.raises(DomainError, match="safe repository-relative"):
        image_build_configuration_digest(
            dockerfile_path=path,
            build_context=".",
            architecture="linux_amd64",
        )


def artifact_for(item: ImageBuild, *, created_at: datetime | None = None) -> OciImageArtifact:
    return OciImageArtifact(
        id=uuid4(),
        build_id=item.id,
        project_id=item.project_id,
        repository_id=item.repository_id,
        source_revision=item.source_revision,
        configuration_digest=item.configuration_digest,
        architecture=item.architecture,
        registry="ghcr.io",
        image_repository="developers-hub/project",
        digest="sha256:" + "c" * 64,
        created_at=created_at or NOW + timedelta(seconds=2),
    )


def customer_workflow_build() -> ImageBuild:
    from hub.domain.delivery.specification import (
        ApplicationHealthCheck,
        ApplicationResources,
        DeploymentSpecification,
    )

    service_configuration = DeploymentSpecification(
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
        target_id="github-actions",
    )
    return ImageBuild.accept_customer_workflow(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        source_revision=REVISION,
        architecture="linux_amd64",
        now=NOW,
        dockerfile_path="Dockerfile",
        build_context=".",
        service_id=uuid4(),
        service_configuration_revision=1,
        service_configuration=service_configuration,
    )


def test_build_pins_source_revision_and_only_successful_build_is_deployable():
    accepted = build()
    assert accepted.configuration_digest == image_build_configuration_digest(
        dockerfile_path="Dockerfile",
        build_context=".",
        architecture="linux_amd64",
    )
    assert accepted.configuration_digest != image_build_configuration_digest(
        dockerfile_path="Dockerfile",
        build_context=".",
        architecture="linux_arm64",
    )
    started = accepted.start(
        generation=1,
        provider_reference="buildkit-job-1",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=10),
        now=NOW + timedelta(seconds=1),
    )
    artifact = artifact_for(started)
    succeeded = started.succeed(
        generation=1,
        claim_token=started.claim_token,
        artifact=artifact,
        now=NOW + timedelta(seconds=3),
    )

    assert succeeded.source_revision == REVISION
    assert succeeded.deployable_artifact == artifact
    assert artifact.image_reference == f"ghcr.io/developers-hub/project@{artifact.digest}"
    assert started.deployable_artifact is None


def test_customer_workflow_build_persists_provider_run_without_a_long_lived_claim():
    accepted = customer_workflow_build()
    assert accepted.execution_strategy is ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
    assert accepted.status is ImageBuildStatus.QUEUED

    started = accepted.start_external(
        generation=accepted.generation, now=NOW + timedelta(seconds=1)
    )
    assert started.status is ImageBuildStatus.RUNNING
    assert started.claim_token is None
    assert started.claim_expires_at is None

    observed = started.record_external_workflow_run(run_id="123456789")
    assert observed.external_workflow_run_id == "123456789"
    assert observed.record_external_workflow_run(run_id="123456789") == observed
    with pytest.raises(TransitionViolation, match="already recorded"):
        observed.record_external_workflow_run(run_id="987654321")
    assert image_build_from_row(image_build_row_from_state(observed)) == observed

    completed = observed.succeed_external(
        artifact=artifact_for(observed, created_at=NOW + timedelta(seconds=2)),
        now=NOW + timedelta(seconds=3),
    )
    assert completed.status is ImageBuildStatus.SUCCEEDED
    assert completed.external_workflow_run_id == "123456789"
    assert completed.deployable_artifact is not None


def test_customer_workflow_build_requires_observed_run_before_accepting_terminal_result():
    started = customer_workflow_build().start_external(generation=1, now=NOW + timedelta(seconds=1))

    with pytest.raises(TransitionViolation, match="unobserved workflow"):
        started.succeed_external(
            artifact=artifact_for(started, created_at=NOW + timedelta(seconds=2)),
            now=NOW + timedelta(seconds=3),
        )
    with pytest.raises(DomainError, match="workflow run identity"):
        started.record_external_workflow_run(run_id="1/../../2")


def test_customer_workflow_retry_clears_the_previous_provider_run():
    failed = (
        customer_workflow_build()
        .start_external(generation=1, now=NOW + timedelta(seconds=1))
        .record_external_workflow_run(run_id="42")
        .fail_external(failure_code="workflow_failed", now=NOW + timedelta(seconds=2))
    )

    retried = failed.retry(now=NOW + timedelta(seconds=3), max_attempts=3)

    assert retried.execution_strategy is ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
    assert retried.generation == 2
    assert retried.external_workflow_run_id is None


def test_customer_workflow_retry_waits_for_confirmed_provider_cancellation():
    cancelled = (
        customer_workflow_build()
        .start_external(generation=1, now=NOW + timedelta(seconds=1))
        .record_external_workflow_run(run_id="42")
        .cancel(generation=1, now=NOW + timedelta(seconds=2))
    )

    with pytest.raises(TransitionViolation, match="cancellation is confirmed"):
        cancelled.retry(now=NOW + timedelta(seconds=3), max_attempts=3)

    confirmed = cancelled.confirm_external_cancellation(now=NOW + timedelta(seconds=4))
    retried = confirmed.retry(now=NOW + timedelta(seconds=5), max_attempts=3)

    assert confirmed.external_cancel_confirmed_at == NOW + timedelta(seconds=4)
    assert retried.generation == 2
    assert retried.external_workflow_run_id is None
    assert retried.external_cancel_confirmed_at is None


def test_build_rejects_artifacts_for_different_inputs_or_without_success_transition():
    accepted = build()
    started = accepted.start(
        generation=1,
        provider_reference="buildkit-job-1",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=10),
        now=NOW + timedelta(seconds=1),
    )
    with pytest.raises(DomainError, match="does not match"):
        started.succeed(
            generation=1,
            claim_token=started.claim_token,
            artifact=replace(artifact_for(started), source_revision=SourceRevision("d" * 40)),
            now=NOW + timedelta(seconds=3),
        )
    with pytest.raises(DomainError, match="successful build"):
        replace(started, status=ImageBuildStatus.SUCCEEDED, completed_at=NOW + timedelta(seconds=3))


def test_build_generation_fences_late_result_after_cancel_and_retry():
    accepted = build()
    started = accepted.start(
        generation=1,
        provider_reference="buildkit-job-1",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=10),
        now=NOW + timedelta(seconds=1),
    )
    cancelled = started.cancel(generation=1, now=NOW + timedelta(seconds=2))
    retried = cancelled.retry(now=NOW + timedelta(seconds=3), max_attempts=3)

    assert retried.generation == 2
    assert retried.attempts == 1
    with pytest.raises(TransitionViolation, match="stale generation"):
        retried.succeed(
            generation=1,
            claim_token=started.claim_token,
            artifact=artifact_for(started),
            now=NOW + timedelta(seconds=4),
        )


def test_build_expired_worker_claim_is_recovered_and_old_result_is_fenced():
    accepted = build()
    old_claim = uuid4()
    started = accepted.start(
        generation=1,
        provider_reference="buildkit-job-1",
        claim_token=old_claim,
        claim_expires_at=NOW + timedelta(seconds=3),
        now=NOW + timedelta(seconds=1),
    )
    with pytest.raises(TransitionViolation, match="active worker claim"):
        started.fail(
            generation=1,
            claim_token=old_claim,
            failure_code="build_failed",
            now=NOW + timedelta(seconds=3),
        )

    new_claim = uuid4()
    recovered = started.reclaim(
        generation=1,
        claim_token=new_claim,
        claim_expires_at=NOW + timedelta(minutes=5),
        now=NOW + timedelta(seconds=3),
    )
    assert recovered.attempts == 2
    assert recovered.generation == started.generation
    with pytest.raises(TransitionViolation, match="active worker claim"):
        recovered.succeed(
            generation=1,
            claim_token=old_claim,
            artifact=artifact_for(recovered),
            now=NOW + timedelta(seconds=4),
        )

    succeeded = recovered.succeed(
        generation=1,
        claim_token=new_claim,
        artifact=artifact_for(recovered),
        now=NOW + timedelta(seconds=4),
    )
    assert succeeded.status is ImageBuildStatus.SUCCEEDED
    assert succeeded.claim_token is None
    assert succeeded.claim_expires_at is None


def test_build_claim_renewal_is_owned_and_must_extend_into_the_future():
    token = uuid4()
    started = build().start(
        generation=1,
        provider_reference="buildkit-job-1",
        claim_token=token,
        claim_expires_at=NOW + timedelta(seconds=5),
        now=NOW + timedelta(seconds=1),
    )
    renewed = started.renew_claim(
        generation=1,
        claim_token=token,
        claim_expires_at=NOW + timedelta(minutes=5),
        now=NOW + timedelta(seconds=2),
    )
    assert renewed.claim_expires_at == NOW + timedelta(minutes=5)
    with pytest.raises(DomainError, match="must extend"):
        started.renew_claim(
            generation=1,
            claim_token=token,
            claim_expires_at=NOW + timedelta(seconds=4),
            now=NOW + timedelta(seconds=2),
        )
    with pytest.raises(TransitionViolation, match="active worker claim"):
        started.renew_claim(
            generation=1,
            claim_token=uuid4(),
            claim_expires_at=NOW + timedelta(minutes=5),
            now=NOW + timedelta(seconds=2),
        )


def test_build_persistence_mapping_roundtrips_success_and_artifact_state():
    accepted = ImageBuild.accept(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        target=build_target(),
        source_revision=REVISION,
        architecture="linux_amd64",
        dockerfile_path="service/Dockerfile",
        build_context="service",
        now=NOW,
    )
    started = accepted.start(
        generation=1,
        provider_reference="buildkit-job-1",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=10),
        now=NOW + timedelta(seconds=1),
    )
    succeeded = started.succeed(
        generation=1,
        claim_token=started.claim_token,
        artifact=artifact_for(started),
        now=NOW + timedelta(seconds=3),
    )

    row = image_build_row_from_state(succeeded)
    restored = image_build_from_row(row)

    assert restored == succeeded
    assert restored.deployable_artifact is not None
    assert restored.dockerfile_path == "service/Dockerfile"
    assert restored.build_context == "service"


@pytest.mark.parametrize(
    ("dockerfile_path", "build_context"),
    [
        ("../Dockerfile", "."),
        ("/Dockerfile", "."),
        ("service/Dockerfile", "other"),
        ("service\\Dockerfile", "."),
        ("service//Dockerfile", "."),
        ("service/Dockerfile", "service/.."),
    ],
)
def test_build_rejects_unsafe_or_inconsistent_repository_paths(dockerfile_path, build_context):
    with pytest.raises(DomainError):
        ImageBuild.accept(
            build_id=uuid4(),
            project_id=uuid4(),
            repository_id=uuid4(),
            target=build_target(),
            source_revision=REVISION,
            architecture="linux_amd64",
            dockerfile_path=dockerfile_path,
            build_context=build_context,
            now=NOW,
        )


@pytest.mark.parametrize("architecture", ["amd64", "linux_s390x", "linux_amd64_extra"])
def test_build_rejects_architectures_without_a_configured_builder(architecture: str) -> None:
    with pytest.raises(DomainError, match="architecture is unsupported"):
        ImageBuild.accept(
            build_id=uuid4(),
            project_id=uuid4(),
            repository_id=uuid4(),
            target=build_target(),
            source_revision=REVISION,
            architecture=architecture,
            now=NOW,
        )


def test_failed_build_has_no_artifact_and_retry_limit_is_enforced():
    accepted = build()
    started = accepted.start(
        generation=1,
        provider_reference="buildkit-job-1",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=10),
        now=NOW + timedelta(seconds=1),
    )
    failed = started.fail(
        generation=1,
        claim_token=started.claim_token,
        failure_code="build_failed",
        now=NOW + timedelta(seconds=2),
    )

    assert failed.deployable_artifact is None
    with pytest.raises(TransitionViolation, match="not eligible"):
        failed.retry(now=NOW + timedelta(seconds=3), max_attempts=1)
    retried = failed.retry(now=NOW + timedelta(seconds=3), max_attempts=2)
    assert retried.status is ImageBuildStatus.QUEUED
    assert retried.generation == 2


def test_build_retry_policy_bounds_retries_and_uses_exponential_backoff():
    policy = ImageBuildRetryPolicy()

    assert policy.permits(attempts=1, retryable=True)
    assert not policy.permits(attempts=3, retryable=True)
    assert not policy.permits(attempts=1, retryable=False)
    assert policy.delay_after(attempts=1) == timedelta(seconds=5)
    assert policy.delay_after(attempts=3) == timedelta(seconds=20)
    assert policy.delay_after(attempts=20) == timedelta(minutes=5)


def test_build_retry_cannot_precede_attempt_completion_and_cancel_requires_consistent_execution():
    started = build().start(
        generation=1,
        provider_reference="buildkit-job-1",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=10),
        now=NOW + timedelta(seconds=1),
    )
    failed = started.fail(
        generation=1,
        claim_token=started.claim_token,
        failure_code="build_failed",
        now=NOW + timedelta(seconds=4),
    )
    with pytest.raises(DomainError, match="before its previous attempt ends"):
        failed.retry(now=NOW + timedelta(seconds=3), max_attempts=2)

    with pytest.raises(DomainError, match="terminal time"):
        replace(
            started,
            status=ImageBuildStatus.CANCELLED,
            completed_at=NOW + timedelta(seconds=2),
            provider_reference=None,
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("digest", "latest"),
        ("registry", "https://ghcr.io"),
        ("registry", "ghcr.io/namespace"),
        ("registry", "ghcr.io:70000"),
        ("image_repository", "../unsafe"),
    ],
)
def test_oci_artifact_rejects_mutable_or_malformed_image_identity(field, value):
    item = build().start(
        generation=1,
        provider_reference="buildkit-job-1",
        claim_token=uuid4(),
        claim_expires_at=NOW + timedelta(minutes=10),
        now=NOW + timedelta(seconds=1),
    )
    artifact = artifact_for(item)
    values = {
        "id": artifact.id,
        "build_id": artifact.build_id,
        "project_id": artifact.project_id,
        "repository_id": artifact.repository_id,
        "source_revision": artifact.source_revision,
        "configuration_digest": artifact.configuration_digest,
        "architecture": artifact.architecture,
        "registry": artifact.registry,
        "image_repository": artifact.image_repository,
        "digest": artifact.digest,
        "created_at": artifact.created_at,
    }
    values[field] = value
    with pytest.raises(DomainError):
        OciImageArtifact(**values)
