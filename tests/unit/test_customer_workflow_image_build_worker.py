"""Durable state transitions for customer-owned build workflows."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from hub.domain.delivery.image_build import ImageBuild, ImageBuildStatus
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from worker.jobs.builds.contracts import (
    ExternalImageBuildObservation,
    ImageBuildTransitionCandidate,
)
from worker.jobs.builds.customer_workflow import CustomerWorkflowImageBuildJob

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)
IMAGE_DIGEST = "sha256:" + "b" * 64


def build() -> ImageBuild:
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
        target_id="github-actions",
    )
    return ImageBuild.accept_customer_workflow(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
        dockerfile_path="Dockerfile",
        build_context=".",
        service_id=uuid4(),
        service_configuration_revision=1,
        service_configuration=specification,
    )


class QueueFake:
    def __init__(self, value: ImageBuild, observed_at: datetime = NOW):
        self.value = value
        self.observed_at = observed_at
        self.scheduled: list[datetime | None] = []

    async def external_candidate(self, *, build_id, generation):
        if (
            self.value.id != build_id
            or self.value.generation != generation
            or self.value.status not in {ImageBuildStatus.QUEUED, ImageBuildStatus.RUNNING}
        ):
            return None
        return ImageBuildTransitionCandidate(self.value, self.observed_at)

    async def persist_external_transition(self, *, expected, build, next_observation_at):
        if self.value != expected.build:
            return False
        self.value = build
        self.scheduled.append(next_observation_at)
        return True

    async def external_cancellation_candidate(self, *, build_id, generation):
        if (
            self.value.id != build_id
            or self.value.generation != generation
            or self.value.status is not ImageBuildStatus.CANCELLED
            or self.value.external_cancel_confirmed_at is not None
        ):
            return None
        return ImageBuildTransitionCandidate(self.value, self.observed_at)

    async def persist_external_cancellation(self, *, expected, build):
        if self.value != expected.build:
            return False
        self.value = build
        return True


class ProviderFake:
    def __init__(self, observation=None, error=None, cancellation_confirmed=True):
        self.observation = observation
        self.error = error
        self.dispatched: list[ImageBuild] = []
        self.observed: list[ImageBuild] = []
        self.cancellation_confirmed = cancellation_confirmed
        self.cancelled: list[ImageBuild] = []

    async def dispatch(self, item):
        self.dispatched.append(item)
        if self.error is not None:
            raise self.error
        return "98765"

    async def observe(self, item):
        self.observed.append(item)
        if self.error is not None:
            raise self.error
        assert self.observation is not None
        return self.observation

    async def cancel(self, item):
        self.cancelled.append(item)
        return self.cancellation_confirmed


def test_customer_build_is_persisted_before_workflow_dispatch_and_poll_is_durable():
    accepted = build()
    queue = QueueFake(accepted)
    provider = ProviderFake()

    processed = asyncio.run(
        CustomerWorkflowImageBuildJob(queue, provider).execute(
            build_id=accepted.id,
            generation=accepted.generation,
        )
    )

    assert processed
    assert queue.value.status is ImageBuildStatus.RUNNING
    assert queue.value.external_workflow_run_id == "98765"
    assert queue.value.claim_token is None
    assert len(provider.dispatched) == 1
    assert provider.dispatched[0].external_workflow_run_id is None
    assert queue.scheduled == [NOW + timedelta(seconds=15)] * 2


def test_customer_build_succeeds_only_from_correlated_immutable_artifact_observation():
    accepted = build().start_external(generation=1, now=NOW + timedelta(seconds=1))
    queue = QueueFake(accepted, NOW + timedelta(seconds=20))
    provider = ProviderFake(
        ExternalImageBuildObservation.from_provider(
            run_id="98765",
            status="succeeded",
            image_digest=IMAGE_DIGEST,
            image_repository="example/api",
            observed_at=NOW + timedelta(seconds=19),
        )
    )

    processed = asyncio.run(
        CustomerWorkflowImageBuildJob(queue, provider).execute(
            build_id=accepted.id,
            generation=accepted.generation,
        )
    )

    assert processed
    assert queue.value.status is ImageBuildStatus.SUCCEEDED
    assert queue.value.external_workflow_run_id == "98765"
    assert queue.value.artifact is not None
    assert queue.value.artifact.image_repository == "example/api"
    assert queue.value.artifact.digest == IMAGE_DIGEST
    assert queue.scheduled == [None]


def test_unobserved_workflow_times_out_without_claiming_success():
    started = build().start_external(generation=1, now=NOW)
    queue = QueueFake(started, NOW + timedelta(minutes=11))
    provider = ProviderFake(
        ExternalImageBuildObservation.from_provider(
            run_id=None,
            status="not_found",
            image_digest=None,
            observed_at=NOW + timedelta(minutes=11),
        )
    )

    asyncio.run(
        CustomerWorkflowImageBuildJob(queue, provider).execute(
            build_id=started.id,
            generation=started.generation,
        )
    )

    assert queue.value.status is ImageBuildStatus.FAILED
    assert queue.value.failure_code == "workflow_run_not_observed"
    assert queue.value.external_workflow_run_id is None
    assert queue.scheduled == [None]


def test_external_build_cancellation_is_confirmed_only_after_provider_terminal_state():
    started = build().start_external(generation=1, now=NOW)
    cancelled = started.cancel(generation=1, now=NOW + timedelta(seconds=1))
    queue = QueueFake(cancelled, NOW + timedelta(seconds=2))
    provider = ProviderFake(cancellation_confirmed=False)
    worker = CustomerWorkflowImageBuildJob(queue, provider)

    pending = asyncio.run(worker.cancel(build_id=cancelled.id, generation=cancelled.generation))
    assert pending
    assert queue.value.external_cancel_confirmed_at is None

    provider.cancellation_confirmed = True
    confirmed = asyncio.run(worker.cancel(build_id=cancelled.id, generation=cancelled.generation))
    assert confirmed
    assert queue.value.external_cancel_confirmed_at == NOW + timedelta(seconds=2)
    assert queue.value.version == cancelled.version + 1
