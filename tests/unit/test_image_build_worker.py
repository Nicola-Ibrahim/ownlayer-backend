import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from hub.domain.delivery.image_build import (
    ImageBuild,
    ImageBuildExecutionStrategy,
    ImageBuildRetryPolicy,
    ImageBuildStatus,
)
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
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
from worker.jobs.builds.build_image import BuildImageJob
from worker.jobs.builds.contracts import (
    ImageBuildClaim,
    ImageBuildClaimCandidate,
    ImageBuildExecutionCancelled,
    ImageBuildExecutionOutput,
    ImageBuildFailure,
    ImageBuildSourceFailure,
    ImageBuildTransitionCandidate,
    PublishedImage,
)
from worker.persistence.image_builds import SQLAlchemyImageBuildExecutionRepository
from worker.providers.github.contracts import GitHubSourceArchive

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)


class _AsyncContext:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_args):
        return None


class _BuildQueueSession:
    def __init__(self):
        self.scalar_calls = 0
        self.claim_query = None
        self.recovery_query = None

    def begin(self):
        return _AsyncContext(self)

    async def scalar(self, query):
        self.scalar_calls += 1
        if self.scalar_calls == 1:
            return NOW
        self.claim_query = query
        return None

    async def execute(self, query):
        self.recovery_query = query
        return []


class _BuildQueueSessions:
    def __init__(self, session):
        self.session = session

    def __call__(self):
        return _AsyncContext(self.session)


def test_hub_managed_worker_claim_query_excludes_customer_workflow_builds():
    session = _BuildQueueSession()
    queue = SQLAlchemyImageBuildExecutionRepository(_BuildQueueSessions(session))

    candidate = asyncio.run(queue.claim_candidate(build_id=uuid4(), generation=1))

    assert candidate is None
    assert session.claim_query is not None
    compiled = session.claim_query.compile(dialect=postgresql.dialect())
    assert "builds.execution_strategy =" in str(compiled)
    assert ImageBuildExecutionStrategy.HUB_MANAGED.value in compiled.params.values()


def test_hub_managed_worker_recovery_query_excludes_customer_workflow_builds():
    session = _BuildQueueSession()
    queue = SQLAlchemyImageBuildExecutionRepository(_BuildQueueSessions(session))

    recoverable = asyncio.run(queue.recoverable_builds())

    assert recoverable == ()
    assert session.recovery_query is not None
    compiled = session.recovery_query.compile(dialect=postgresql.dialect())
    assert "builds.execution_strategy =" in str(compiled)
    assert ImageBuildExecutionStrategy.HUB_MANAGED.value in compiled.params.values()


def build() -> ImageBuild:
    target = InfrastructureTarget(
        id="builder",
        name="Isolated builder",
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
        available=True,
        configuration_reference="BACKEND_BUILD_DOCKER_URL",
        capacity=Capacity(5, 8000, 8_000_000_000, 50_000_000_000),
    )
    accepted = ImageBuild.accept(
        build_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        target=target,
        source_revision=SourceRevision("a" * 40),
        architecture="linux_amd64",
        now=NOW,
    )
    return accepted


class QueueFake:
    def __init__(self, build: ImageBuild | None) -> None:
        self.claim_candidate_value = (
            ImageBuildClaimCandidate(build, NOW) if build is not None else None
        )
        self.claim_value: ImageBuildClaim | None = None
        self.transitions: list[tuple[ImageBuild, datetime | None, str | None]] = []
        self.transition_options: list[dict] = []
        self.environment = None

    async def claim_candidate(self, **_kwargs):
        return self.claim_candidate_value

    async def persist_claim(self, *, build, **_kwargs):
        assert build.claim_token is not None
        self.environment = _kwargs.get("environment") or self.environment
        self.claim_value = ImageBuildClaim(build, build.claim_token)
        return self.claim_value

    async def transition_candidate(self, _claim):
        if self.claim_value is None:
            return None
        assert self.claim_value.build.started_at is not None
        observed_at = self.claim_value.build.started_at + timedelta(seconds=2)
        return ImageBuildTransitionCandidate(self.claim_value.build, observed_at, self.environment)

    async def persist_transition(self, *, build, retry_at, **_kwargs):
        self.transitions.append((build, retry_at, _kwargs.get("build_log")))
        self.transition_options.append(_kwargs)
        if _kwargs.get("environment") is not None:
            self.environment = _kwargs["environment"]
        return True

    async def recoverable_builds(self, _limit=100):
        return ()


class SourceFake:
    def __init__(self, source_revision: SourceRevision | None = None, error=None) -> None:
        self.source_revision = source_revision
        self.error = error
        self.calls = 0

    async def source_archive(self, build: ImageBuild):
        self.calls += 1
        if self.error is not None:
            raise self.error
        revision = self.source_revision or build.source_revision
        return GitHubSourceArchive(revision, b"zip source")


class BuilderFake:
    def __init__(self, error=None) -> None:
        self.error = error
        self.calls = 0

    async def build_and_publish(self, _build: ImageBuild, _archive: bytes, _cancellation):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ImageBuildExecutionOutput(
            PublishedImage("ghcr.io", "projects/p/repositories/r", "sha256:" + "b" * 64),
            "Step 1/2\\nSuccessfully built image\\n",
        )


def test_worker_fetches_the_pinned_revision_then_publishes_and_completes():
    accepted = build()
    queue = QueueFake(accepted)
    source = SourceFake()
    builder = BuilderFake()

    processed = asyncio.run(
        BuildImageJob(queue, source, builder, ImageBuildRetryPolicy()).execute(
            build_id=accepted.id, generation=accepted.generation
        )
    )

    assert processed is True
    assert source.calls == 1
    assert builder.calls == 1
    assert queue.transitions[0][0].status is ImageBuildStatus.SUCCEEDED
    assert queue.transitions[0][0].artifact is not None
    assert queue.transitions[0][0].artifact.digest == "sha256:" + "b" * 64
    assert queue.transitions[0][1] is None
    assert queue.transitions[0][2] == "Step 1/2\\nSuccessfully built image\\n"


def test_worker_applies_a_deadline_to_source_retrieval_and_records_retryable_timeout():
    class SlowSource(SourceFake):
        async def source_archive(self, _build):
            await asyncio.sleep(10)
            raise AssertionError("source retrieval should be cancelled by the build deadline")

    class RecordingWorker(BuildImageJob):
        def __init__(
            self,
            queue: QueueFake,
            source: SlowSource,
            builder: BuilderFake,
            retry_policy: ImageBuildRetryPolicy,
            *,
            execution_timeout_seconds=1800,
        ):
            super().__init__(
                queue,
                source,
                builder,
                retry_policy,
                execution_timeout_seconds=execution_timeout_seconds,
            )
            self.recorded_failures: list[tuple[str, bool]] = []

        async def _record_failure(
            self,
            claim: ImageBuildClaim,
            failure_code: str,
            *,
            retryable: bool = False,
            build_log: str | None = None,
        ) -> bool:
            self.recorded_failures.append((failure_code, retryable))
            return await super()._record_failure(
                claim,
                failure_code,
                retryable=retryable,
                build_log=build_log,
            )

    accepted = build()
    queue = QueueFake(accepted)
    worker = RecordingWorker(
        queue,
        SlowSource(),
        BuilderFake(),
        ImageBuildRetryPolicy(),
        execution_timeout_seconds=1,
    )
    processed = asyncio.run(worker.execute(build_id=accepted.id, generation=accepted.generation))

    assert processed is True
    assert len(queue.transitions) == 1
    failed_attempt = queue.transitions[0][0]
    assert failed_attempt.status is ImageBuildStatus.QUEUED
    assert failed_attempt.attempts == 1
    assert queue.transitions[0][1] == NOW + timedelta(seconds=7)
    assert worker.recorded_failures == [("build_execution_timeout", True)]


def test_worker_discards_cancelled_provider_execution_without_recording_failure():
    accepted = build()
    queue = QueueFake(accepted)
    source = SourceFake()
    builder = BuilderFake(error=ImageBuildExecutionCancelled())

    processed = asyncio.run(
        BuildImageJob(queue, source, builder, ImageBuildRetryPolicy()).execute(
            build_id=accepted.id, generation=accepted.generation
        )
    )

    assert processed is True
    assert builder.calls == 1
    assert queue.transitions == []


def test_preview_build_lifecycle_is_committed_with_build_claim_and_completion():
    accepted = build()
    deployment_specification = DeploymentSpecification(
        service_name="preview",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(500, 512 * 1024 * 1024),
        dependencies=(),
        environment=(),
        preview_enabled=True,
        preview_lifetime_hours=4,
        target_id="runtime",
    )
    environment = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=accepted.project_id,
        definition=Environment(uuid4(), accepted.project_id, EnvironmentName("preview"), 7200),
        owner_id=uuid4(),
        source_repository_id=accepted.repository_id,
        source_revision=accepted.source_revision,
        build_id=accepted.id,
        pull_request_number=42,
        deployment_specification=deployment_specification,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(hours=1),
    )
    queue = QueueFake(accepted)
    queue.claim_candidate_value = ImageBuildClaimCandidate(accepted, NOW, environment)
    worker = BuildImageJob(queue, SourceFake(), BuilderFake(), ImageBuildRetryPolicy())

    asyncio.run(worker.execute(build_id=accepted.id, generation=accepted.generation))

    assert queue.transitions[0][0].status is ImageBuildStatus.SUCCEEDED
    assert queue.environment is not None
    assert queue.environment.status is EnvironmentInstanceStatus.PREPARING
    assert queue.environment.build_id == accepted.id
    assert queue.environment.build_ready is True
    assert queue.transition_options[0]["preview_deployment_handoff"] is True


def test_preview_build_completion_hands_off_when_resource_was_ready_first():
    accepted = build()
    environment_id, resource_id = uuid4(), uuid4()
    environment = EnvironmentInstance.request(
        instance_id=environment_id,
        project_id=accepted.project_id,
        definition=Environment(uuid4(), accepted.project_id, EnvironmentName("preview")),
        owner_id=uuid4(),
        source_repository_id=accepted.repository_id,
        source_revision=accepted.source_revision,
        build_id=accepted.id,
        pull_request_number=42,
        deployment_specification=DeploymentSpecification(
            service_name="preview",
            dockerfile="Dockerfile",
            build_context=".",
            port=8000,
            health_check=ApplicationHealthCheck("/health"),
            resources=ApplicationResources(500, 512 * 1024 * 1024),
            dependencies=(),
            environment=(),
            preview_enabled=True,
            preview_lifetime_hours=4,
            target_id="runtime",
        ),
        resources=(EnvironmentDependency(resource_id, accepted.project_id, environment_id),),
        deployments=(),
        now=NOW - timedelta(seconds=2),
        expires_at=NOW + timedelta(hours=1),
    )
    environment = environment.confirm_resource_ready(
        generation=environment.generation,
        resource_id=resource_id,
        project_id=environment.project_id,
        environment_id=environment.id,
        now=NOW - timedelta(seconds=1),
    )
    queue = QueueFake(accepted)
    queue.claim_candidate_value = ImageBuildClaimCandidate(accepted, NOW, environment)
    worker = BuildImageJob(queue, SourceFake(), BuilderFake(), ImageBuildRetryPolicy())

    asyncio.run(worker.execute(build_id=accepted.id, generation=accepted.generation))

    assert queue.transitions[0][0].status is ImageBuildStatus.SUCCEEDED
    updated_environment = queue.environment
    assert updated_environment is not None
    assert updated_environment.build_ready is True
    assert updated_environment.ready_resource_ids == frozenset({resource_id})
    assert updated_environment.preview_deployment_is_ready
    assert queue.transition_options[0]["preview_deployment_handoff"] is True


def test_preview_build_finishing_after_expiry_completes_and_expires_environment():
    accepted = build()
    environment = EnvironmentInstance.request(
        instance_id=uuid4(),
        project_id=accepted.project_id,
        definition=Environment(uuid4(), accepted.project_id, EnvironmentName("preview"), 7200),
        owner_id=uuid4(),
        source_repository_id=accepted.repository_id,
        source_revision=accepted.source_revision,
        build_id=accepted.id,
        resources=(),
        deployments=(),
        now=NOW,
        expires_at=NOW + timedelta(seconds=1),
    )
    queue = QueueFake(accepted)
    queue.claim_candidate_value = ImageBuildClaimCandidate(accepted, NOW, environment)
    worker = BuildImageJob(queue, SourceFake(), BuilderFake(), ImageBuildRetryPolicy())

    asyncio.run(worker.execute(build_id=accepted.id, generation=accepted.generation))

    assert queue.transitions[0][0].status is ImageBuildStatus.SUCCEEDED
    assert queue.environment is not None
    assert queue.environment.status is EnvironmentInstanceStatus.DELETED


def test_worker_handler_applies_the_domain_claim_for_a_queued_build():
    accepted = build()
    queue = QueueFake(accepted)
    worker = BuildImageJob(queue, SourceFake(), BuilderFake(), ImageBuildRetryPolicy())

    claim = asyncio.run(worker._claim(build_id=accepted.id, generation=accepted.generation))

    assert claim is not None
    assert claim.build.status is ImageBuildStatus.RUNNING
    assert claim.build.provider_reference == f"docker-build:{accepted.id}:1"
    assert claim.build.attempts == 1
    assert claim.claim_token != accepted.claim_token


def test_worker_handler_renews_a_claim_through_domain_behavior():
    accepted = build()
    queue = QueueFake(accepted)
    worker = BuildImageJob(queue, SourceFake(), BuilderFake(), ImageBuildRetryPolicy())
    claim = asyncio.run(worker._claim(build_id=accepted.id, generation=accepted.generation))
    assert claim is not None

    renewed = asyncio.run(worker._renew_claim(claim))

    assert renewed
    updated = queue.transitions[-1][0]
    assert updated.claim_token == claim.claim_token
    assert updated.claim_expires_at is not None
    assert claim.build.claim_expires_at is not None
    assert updated.claim_expires_at > claim.build.claim_expires_at


def test_worker_handler_reclaims_a_lease_expired_build_through_domain_behavior():
    queued = build()
    old_claim_token = uuid4()
    running = queued.start(
        generation=queued.generation,
        provider_reference=f"docker-build:{queued.id}:{queued.generation}",
        claim_token=old_claim_token,
        claim_expires_at=NOW + timedelta(seconds=2),
        now=NOW + timedelta(seconds=1),
    )
    queue = QueueFake(running)
    queue.claim_candidate_value = ImageBuildClaimCandidate(running, NOW + timedelta(seconds=3))
    worker = BuildImageJob(queue, SourceFake(), BuilderFake(), ImageBuildRetryPolicy())

    claim = asyncio.run(worker._claim(build_id=running.id, generation=running.generation))

    assert claim is not None
    assert claim.build.status is ImageBuildStatus.RUNNING
    assert claim.build.attempts == 2
    assert claim.build.claim_token != old_claim_token
    assert claim.build.provider_reference == running.provider_reference


def test_worker_refuses_source_that_does_not_match_the_accepted_commit():
    accepted = build()
    queue = QueueFake(accepted)
    source = SourceFake(SourceRevision("c" * 40))
    builder = BuilderFake()

    asyncio.run(
        BuildImageJob(queue, source, builder, ImageBuildRetryPolicy()).execute(
            build_id=accepted.id, generation=accepted.generation
        )
    )

    assert builder.calls == 0
    assert queue.transitions[0][0].status is ImageBuildStatus.FAILED
    assert queue.transitions[0][0].failure_code == "source_revision_mismatch"
    assert queue.transitions[0][1] is None


def test_worker_uses_safe_provider_failures_and_bounded_retry_decision():
    accepted = build()
    queue = QueueFake(accepted)
    source = SourceFake(
        error=ImageBuildSourceFailure("source_provider_unavailable", retryable=True)
    )

    asyncio.run(
        BuildImageJob(queue, source, BuilderFake(), ImageBuildRetryPolicy()).execute(
            build_id=accepted.id, generation=accepted.generation
        )
    )

    assert queue.transitions[0][0].status is ImageBuildStatus.QUEUED
    assert queue.transitions[0][0].generation == accepted.generation + 1
    assert queue.transitions[0][1] == NOW + timedelta(seconds=7)


def test_worker_retries_only_typed_transient_image_build_failures():
    accepted = build()
    queue = QueueFake(accepted)
    failure = ImageBuildFailure(
        "image_build_provider_unavailable", retryable=True, log_content="partial build output"
    )
    builder = BuilderFake(error=failure)

    asyncio.run(
        BuildImageJob(queue, SourceFake(), builder, ImageBuildRetryPolicy()).execute(
            build_id=accepted.id, generation=accepted.generation
        )
    )

    assert queue.transitions[0][0].status is ImageBuildStatus.QUEUED
    assert queue.transitions[0][0].failure_code is None
    assert queue.transitions[0][1] == NOW + timedelta(seconds=7)
    assert queue.transitions[0][2] == "partial build output"


def test_worker_fails_build_without_a_configured_isolated_builder():
    accepted = build()
    queue = QueueFake(accepted)

    asyncio.run(
        BuildImageJob(queue, SourceFake(), None, ImageBuildRetryPolicy()).execute(
            build_id=accepted.id, generation=accepted.generation
        )
    )

    assert queue.transitions[0][0].status is ImageBuildStatus.FAILED
    assert queue.transitions[0][0].failure_code == "builder_unavailable"
