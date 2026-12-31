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
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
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
        configuration_reference="WORKER_BUILD_TARGET",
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
        image_repository="projects/service",
        digest="sha256:" + "c" * 64,
        created_at=created_at or NOW + timedelta(seconds=2),
    )


def succeed(item: ImageBuild) -> ImageBuild:
    return item.apply_worker_result(
        generation=item.generation,
        expected_version=item.version,
        attempt=1,
        outcome="succeeded",
        started_at=NOW + timedelta(seconds=1),
        completed_at=NOW + timedelta(seconds=3),
        artifact=artifact_for(item),
    )


def test_build_requires_available_build_target_and_pins_configuration() -> None:
    with pytest.raises(InfrastructureTargetUnavailable):
        ImageBuild.accept(
            build_id=uuid4(),
            project_id=uuid4(),
            repository_id=uuid4(),
            target=build_target(frozenset(), available=False),
            source_revision=REVISION,
            architecture="linux_amd64",
            now=NOW,
        )
    accepted = build()
    assert accepted.configuration_digest == image_build_configuration_digest(
        dockerfile_path="Dockerfile", build_context=".", architecture="linux_amd64"
    )
    assert accepted.deployable_artifact is None


@pytest.mark.parametrize("path", ["../Dockerfile", "/Dockerfile", "nested\\Dockerfile"])
def test_build_rejects_unsafe_repository_paths(path: str) -> None:
    with pytest.raises(DomainError):
        ImageBuild.accept(
            build_id=uuid4(),
            project_id=uuid4(),
            repository_id=uuid4(),
            target=build_target(),
            source_revision=REVISION,
            architecture="linux_amd64",
            dockerfile_path=path,
            now=NOW,
        )


def test_worker_result_persists_immutable_artifact_and_round_trips() -> None:
    completed = succeed(build())
    assert completed.status is ImageBuildStatus.SUCCEEDED
    assert completed.deployable_artifact == completed.artifact
    assert completed.artifact is not None
    assert completed.artifact.image_reference.endswith("@sha256:" + "c" * 64)
    assert image_build_from_row(image_build_row_from_state(completed)) == completed


def test_worker_result_rejects_mismatched_artifact_and_stale_generation() -> None:
    accepted = build()
    with pytest.raises(DomainError, match="does not match"):
        accepted.apply_worker_result(
            generation=1,
            expected_version=0,
            attempt=1,
            outcome="succeeded",
            started_at=NOW + timedelta(seconds=1),
            completed_at=NOW + timedelta(seconds=3),
            artifact=replace(artifact_for(accepted), source_revision=SourceRevision("d" * 40)),
        )
    retried = accepted.cancel(generation=1, now=NOW + timedelta(seconds=2)).retry(
        now=NOW + timedelta(seconds=3), max_attempts=3
    )
    with pytest.raises(TransitionViolation, match="stale generation"):
        retried.apply_worker_result(
            generation=1,
            expected_version=retried.version,
            attempt=1,
            outcome="failed",
            started_at=NOW + timedelta(seconds=4),
            completed_at=NOW + timedelta(seconds=5),
            failure_code="builder_failed",
        )


def test_customer_workflow_build_accepts_immutable_artifact_result() -> None:
    spec = DeploymentSpecification(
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
    accepted = ImageBuild.accept_customer_workflow(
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
        service_configuration=spec,
    )
    assert accepted.execution_strategy is ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
    completed = succeed(accepted)
    assert completed.status is ImageBuildStatus.SUCCEEDED


def test_failed_build_retry_policy_and_mapping_are_fenced() -> None:
    accepted = build()
    failed = accepted.apply_worker_result(
        generation=1,
        expected_version=0,
        attempt=1,
        outcome="failed",
        started_at=NOW + timedelta(seconds=1),
        completed_at=NOW + timedelta(seconds=2),
        failure_code="builder_failed",
    )
    assert failed.deployable_artifact is None
    retried = failed.retry(now=NOW + timedelta(seconds=3), max_attempts=2)
    assert retried.generation == 2
    assert image_build_from_row(image_build_row_from_state(retried)) == retried
    policy = ImageBuildRetryPolicy()
    assert policy.permits(attempts=1, retryable=True)
    assert not policy.permits(attempts=3, retryable=True)
    assert policy.delay_after(attempts=3) == timedelta(seconds=20)
