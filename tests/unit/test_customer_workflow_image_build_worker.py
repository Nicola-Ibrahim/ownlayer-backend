"""Worker-owned state transitions for customer-owned build workflows."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from ownlayer_contracts.delivery import (
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
)
from worker.jobs.builds.contracts import (
    ExternalImageBuildObservation,
    ExternalImageBuildProviderFailure,
    ImageBuildProviderInput,
)
from worker.jobs.builds.customer_workflow import CustomerWorkflowImageBuildJob
from worker.jobs.builds.execution_contracts import ImageBuildExecutionLease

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


def build_context(value: ImageBuild) -> ImageBuildExecutionContext:
    return ImageBuildExecutionContext(
        build_id=value.id,
        project_id=value.project_id,
        repository_id=value.repository_id,
        generation=value.generation,
        version=value.version,
        attempt=value.attempts,
        source_commit_sha=value.source_revision.commit_sha,
        configuration_digest=value.configuration_digest,
        architecture=value.architecture,
        dockerfile_path=value.dockerfile_path,
        build_context=value.build_context,
        target_id=value.target_id,
        execution_strategy="customer_github_actions",
        service_id=value.service_id,
        service_configuration_revision=value.service_configuration_revision,
        service_name=value.service_configuration.service_name,
    )


class WorkerQueueFake:
    def __init__(self, value: ImageBuild, started_at: datetime = NOW) -> None:
        self.context = build_context(value)
        self.started_at = started_at
        self.attempt = 0
        self.workflow_run_id = None
        self.dispatch_started = False
        self.scheduled_attempts: list[int] = []
        self.scheduled_cancellations = 0
        self.results = []

    async def accept(self, context):
        return (context.build_id, context.generation, context.version) == (
            self.context.build_id,
            self.context.generation,
            self.context.version,
        )

    async def claim(self, *, build_id, generation, attempt, execution_strategy):
        if (build_id, generation, execution_strategy) != (
            self.context.build_id,
            self.context.generation,
            "customer_github_actions",
        ):
            return None
        if attempt is not None and attempt != self.attempt + 1:
            return None
        self.attempt += 1
        return ImageBuildExecutionLease(
            build_id=build_id,
            project_id=self.context.project_id,
            generation=generation,
            expected_version=self.context.version,
            attempt=self.attempt,
            execution_strategy=execution_strategy,
            workflow_run_id=self.workflow_run_id,
            workflow_dispatch_started=self.dispatch_started,
            claim_token=uuid4(),
            started_at=self.started_at,
        )

    async def defer_customer_observation(
        self,
        _lease,
        *,
        workflow_run_id,
        dispatch_started,
        available_at,
        cancellation_requested=False,
    ):
        self.workflow_run_id = self.workflow_run_id or workflow_run_id
        self.dispatch_started = self.dispatch_started or dispatch_started
        if cancellation_requested:
            self.scheduled_cancellations += 1
        else:
            self.scheduled_attempts.append(self.attempt + 1)
        return True

    async def finish(self, lease, **result):
        self.results.append((lease, result))
        return True


class ProviderFake:
    def __init__(self, observation=None, error=None, cancellation_confirmed=True):
        self.observation = observation
        self.error = error
        self.dispatched: list[ImageBuildProviderInput] = []
        self.observed: list[ImageBuildProviderInput] = []
        self.cancellation_confirmed = cancellation_confirmed
        self.cancelled: list[ImageBuildProviderInput] = []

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


class ContextReaderFake:
    def __init__(self, queue: WorkerQueueFake) -> None:
        self.queue = queue

    async def load(self, request: ImageBuildExecutionContextRequest) -> ImageBuildExecutionContext:
        assert self.queue.context.build_id == request.build_id
        assert self.queue.context.generation == request.generation
        return self.queue.context


def test_dispatch_persists_worker_run_reference_and_schedules_observation():
    accepted = build()
    queue = WorkerQueueFake(accepted)
    provider = ProviderFake()

    processed = asyncio.run(
        CustomerWorkflowImageBuildJob(queue, provider, ContextReaderFake(queue)).execute(
            build_id=accepted.id, generation=accepted.generation
        )
    )

    assert processed
    assert len(provider.dispatched) == 1
    assert provider.dispatched[0].external_workflow_run_id is None
    assert queue.workflow_run_id == "98765"
    assert queue.dispatch_started
    assert queue.scheduled_attempts == [2]


def test_customer_build_succeeds_only_from_correlated_immutable_artifact_observation():
    accepted = build()
    queue = WorkerQueueFake(accepted, NOW + timedelta(seconds=1))
    queue.attempt = 1
    queue.workflow_run_id = "98765"
    queue.dispatch_started = True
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
        CustomerWorkflowImageBuildJob(queue, provider, ContextReaderFake(queue)).execute(
            build_id=accepted.id, generation=accepted.generation, attempt=2
        )
    )

    assert processed
    lease, result = queue.results[0]
    assert lease.attempt == 2
    assert result["outcome"] == "succeeded"
    assert result["image_digest"] == IMAGE_DIGEST
    assert result["external_workflow_run_id"] == "98765"
    assert provider.observed[0].external_workflow_run_id == "98765"


def test_unobserved_workflow_times_out_without_claiming_success():
    accepted = build()
    started_at = datetime.now(UTC) - timedelta(minutes=11)
    queue = WorkerQueueFake(accepted, started_at)
    queue.attempt = 1
    queue.dispatch_started = True
    provider = ProviderFake(
        ExternalImageBuildObservation.from_provider(
            run_id=None,
            status="not_found",
            image_digest=None,
            observed_at=datetime.now(UTC),
        )
    )

    asyncio.run(
        CustomerWorkflowImageBuildJob(queue, provider, ContextReaderFake(queue)).execute(
            build_id=accepted.id, generation=accepted.generation, attempt=2
        )
    )

    assert queue.results[0][1]["failure_code"] == "workflow_run_not_observed"
    assert queue.results[0][1]["external_workflow_run_id"] is None


def test_customer_build_provider_retries_preserve_worker_owned_state():
    accepted = build()
    queue = WorkerQueueFake(accepted)
    provider = ProviderFake(
        error=ExternalImageBuildProviderFailure("provider_busy", retryable=True)
    )

    asyncio.run(
        CustomerWorkflowImageBuildJob(queue, provider, ContextReaderFake(queue)).execute(
            build_id=accepted.id, generation=accepted.generation
        )
    )

    assert queue.results[0][1]["failure_code"] == "provider_busy"
    assert queue.results[0][1]["retryable"] is True
    assert queue.dispatch_started is False


def test_external_build_cancellation_is_retried_until_provider_confirms_terminal_state():
    accepted = build()
    queue = WorkerQueueFake(accepted)
    queue.attempt = 1
    queue.workflow_run_id = "98765"
    queue.dispatch_started = True
    provider = ProviderFake(cancellation_confirmed=False)
    worker = CustomerWorkflowImageBuildJob(queue, provider, ContextReaderFake(queue))

    pending = asyncio.run(worker.cancel(build_id=accepted.id, generation=accepted.generation))
    assert pending
    assert queue.scheduled_cancellations == 1
    assert queue.results == []

    provider.cancellation_confirmed = True
    confirmed = asyncio.run(worker.cancel(build_id=accepted.id, generation=accepted.generation))
    assert confirmed
    assert queue.results[0][1]["failure_code"] == "workflow_cancelled"
