from dataclasses import replace
from datetime import timedelta

import pytest

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentStatus,
    ApplicationEndpoint,
)
from hub.domain.errors import DomainError, TransitionViolation
from hub.infra.persistence.delivery.mapping import (
    application_deployment_from_row,
    application_deployment_row_from_state,
)
from tests.unit.deployment_fixtures import NOW, requested_deployment


def deploy(deployment: ApplicationDeployment) -> ApplicationDeployment:
    return deployment.apply_execution_observation(
        generation=deployment.generation,
        expected_version=deployment.version,
        operation="deploying",
        outcome="succeeded",
        attempt=1,
        started_at=NOW + timedelta(seconds=5),
        completed_at=NOW + timedelta(seconds=6),
        endpoint=ApplicationEndpoint("https://preview.example.test", "route-123"),
    )


def ready(deployment: ApplicationDeployment) -> ApplicationDeployment:
    verifying = deploy(deployment)
    return verifying.apply_execution_observation(
        generation=verifying.generation,
        expected_version=verifying.version,
        operation="verifying",
        outcome="succeeded",
        attempt=1,
        started_at=NOW + timedelta(seconds=7),
        completed_at=NOW + timedelta(seconds=8),
        healthy=True,
    )


def test_deployment_requires_successful_immutable_build_and_accepted_target() -> None:
    deployment = requested_deployment()
    assert deployment.status is ApplicationDeploymentStatus.REQUESTED
    assert deployment.artifact.digest.startswith("sha256:")
    assert deployment.public_endpoint is None


def test_execution_observations_drive_endpoint_health_and_persistence() -> None:
    deployment = requested_deployment()
    verifying = deploy(deployment)
    assert verifying.status is ApplicationDeploymentStatus.VERIFYING
    assert verifying.public_endpoint is None
    assert verifying.endpoint is not None

    completed = ready(deployment)
    assert completed.status is ApplicationDeploymentStatus.READY
    assert completed.public_endpoint == completed.endpoint
    assert (
        application_deployment_from_row(application_deployment_row_from_state(completed))
        == completed
    )


def test_stale_generation_and_version_cannot_change_deployment() -> None:
    deployment = requested_deployment()
    newer = replace(deployment, version=deployment.version + 1)
    with pytest.raises(TransitionViolation, match="stale or invalid"):
        newer.apply_execution_observation(
            generation=deployment.generation,
            expected_version=deployment.version,
            operation="deploying",
            outcome="failed",
            attempt=1,
            started_at=NOW + timedelta(seconds=5),
            completed_at=NOW + timedelta(seconds=6),
            failure_code="provider_unavailable",
        )
    cancelled = deployment.cancel(generation=deployment.generation, now=NOW + timedelta(seconds=5))
    with pytest.raises(TransitionViolation, match="stale generation"):
        cancelled.apply_execution_observation(
            generation=deployment.generation,
            expected_version=cancelled.version,
            operation="deploying",
            outcome="failed",
            attempt=1,
            started_at=NOW + timedelta(seconds=6),
            completed_at=NOW + timedelta(seconds=7),
            failure_code="provider_unavailable",
        )


def test_failed_health_check_hides_endpoint_and_retry_advances_generation() -> None:
    verifying = deploy(requested_deployment())
    failed = verifying.apply_execution_observation(
        generation=verifying.generation,
        expected_version=verifying.version,
        operation="verifying",
        outcome="succeeded",
        attempt=1,
        started_at=NOW + timedelta(seconds=7),
        completed_at=NOW + timedelta(seconds=8),
        healthy=False,
    )
    assert (
        failed.status is ApplicationDeploymentStatus.READY
        or failed.status is ApplicationDeploymentStatus.VERIFYING
    )
    # A failed health observation remains retryable until its bounded health window expires.
    if failed.status is ApplicationDeploymentStatus.VERIFYING:
        failed = failed.apply_execution_observation(
            generation=failed.generation,
            expected_version=failed.version,
            operation="verifying",
            outcome="succeeded",
            attempt=1,
            started_at=NOW + timedelta(seconds=9),
            completed_at=NOW + timedelta(seconds=100),
            healthy=False,
        )
    assert failed.status is ApplicationDeploymentStatus.FAILED
    assert failed.public_endpoint is None
    retried = failed.retry(now=NOW + timedelta(seconds=101), max_attempts=3)
    assert retried.status is ApplicationDeploymentStatus.REQUESTED
    assert retried.generation == failed.generation + 1


def test_cleanup_requires_provider_absence_observation() -> None:
    deployment = ready(requested_deployment()).request_deletion(now=NOW + timedelta(seconds=9))
    still_present = deployment.apply_execution_observation(
        generation=deployment.generation,
        expected_version=deployment.version,
        operation="deleting",
        outcome="succeeded",
        attempt=1,
        started_at=NOW + timedelta(seconds=10),
        completed_at=NOW + timedelta(seconds=11),
        provider_absent=False,
    )
    assert still_present.status is ApplicationDeploymentStatus.DELETING
    deleted = still_present.apply_execution_observation(
        generation=still_present.generation,
        expected_version=still_present.version,
        operation="deleting",
        outcome="succeeded",
        attempt=2,
        started_at=NOW + timedelta(seconds=12),
        completed_at=NOW + timedelta(seconds=13),
        provider_absent=True,
    )
    assert deleted.status is ApplicationDeploymentStatus.DELETED
    assert deleted.public_endpoint is None


def test_incompatible_observations_are_rejected() -> None:
    deployment = requested_deployment()
    with pytest.raises(DomainError, match="completion cannot predate"):
        deployment.apply_execution_observation(
            generation=deployment.generation,
            expected_version=deployment.version,
            operation="deploying",
            outcome="failed",
            attempt=1,
            started_at=NOW + timedelta(seconds=6),
            completed_at=NOW + timedelta(seconds=5),
            failure_code="provider_unavailable",
        )
    with pytest.raises(DomainError, match="health observation must be boolean"):
        deploy(deployment).apply_execution_observation(
            generation=deployment.generation,
            expected_version=deployment.version + 1,
            operation="verifying",
            outcome="succeeded",
            attempt=1,
            started_at=NOW + timedelta(seconds=7),
            completed_at=NOW + timedelta(seconds=8),
            healthy=None,
        )
