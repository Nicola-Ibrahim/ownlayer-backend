import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from hub.domain.delivery.image_build import ImageBuild, ImageBuildExecutionStrategy
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from ownlayer_contracts.delivery import ImageBuildExecutionContext
from worker.jobs.builds.build_image import BuildImageJob
from worker.jobs.builds.contracts import (
    ImageBuildExecutionOutput,
    ImageBuildProviderInput,
    ImageBuildSourceFailure,
    PublishedImage,
)
from worker.jobs.builds.execution_contracts import ImageBuildExecutionLease
from worker.providers.github.contracts import GitHubSourceArchive

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)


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


def build_context() -> ImageBuildExecutionContext:
    accepted = build()
    return ImageBuildExecutionContext(
        build_id=accepted.id,
        project_id=accepted.project_id,
        repository_id=accepted.repository_id,
        generation=accepted.generation,
        version=accepted.version,
        attempt=accepted.attempts,
        source_commit_sha=accepted.source_revision.commit_sha,
        configuration_digest=accepted.configuration_digest,
        architecture=accepted.architecture,
        dockerfile_path=accepted.dockerfile_path,
        build_context=accepted.build_context,
        target_id=accepted.target_id,
        execution_strategy=ImageBuildExecutionStrategy.HUB_MANAGED.value,
    )


class ContextReaderFake:
    def __init__(self, context: ImageBuildExecutionContext) -> None:
        self.context = context
        self.requests = []

    async def load(self, request):
        self.requests.append(request)
        return self.context


class ExecutionRepositoryFake:
    def __init__(self, *, finish_result: bool = True, claim: bool = True) -> None:
        self.finish_result = finish_result
        self.claim_enabled = claim
        self.accepted = []
        self.claims = []
        self.heartbeats = []
        self.results = []
        self.lease = None

    async def accept(self, context):
        self.accepted.append(context)
        return True

    async def claim(self, *, build_id, generation, attempt, execution_strategy):
        self.claims.append((build_id, generation, attempt, execution_strategy))
        if not self.claim_enabled:
            return None
        self.lease = ImageBuildExecutionLease(
            build_id=build_id,
            project_id=self.accepted[-1].project_id,
            generation=generation,
            expected_version=self.accepted[-1].version,
            attempt=attempt,
            execution_strategy=execution_strategy,
            workflow_run_id=None,
            workflow_dispatch_started=False,
            claim_token=uuid4(),
            started_at=NOW,
        )
        return self.lease

    async def heartbeat(self, lease):
        self.heartbeats.append(lease)
        return True

    async def finish(self, lease, **result):
        self.results.append((lease, result))
        return self.finish_result

    async def recover_due(self, **_kwargs):
        return 0


class SourceFake:
    def __init__(self, *, revision: str | None = None, error=None) -> None:
        self.revision = revision
        self.error = error
        self.calls = 0

    async def source_archive(self, context):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return GitHubSourceArchive(self.revision or context.source_commit_sha, b"zip source")


class BuilderFake:
    def __init__(self, error=None) -> None:
        self.error = error
        self.calls = 0

    async def build_and_publish(self, _build: ImageBuildProviderInput, _archive, _cancellation):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ImageBuildExecutionOutput(
            PublishedImage("ghcr.io", "projects/p/repositories/r", "sha256:" + "b" * 64),
            "Step 1/2\\nSuccessfully built image\\n",
        )


def worker(context, repository, source, builder, *, timeout=1800):
    return BuildImageJob(
        repository,
        source,
        builder,
        ContextReaderFake(context),
        execution_timeout_seconds=timeout,
    )


def test_worker_uses_backend_context_and_publishes_fenced_success_result():
    context = build_context()
    repository = ExecutionRepositoryFake()
    source = SourceFake()
    builder = BuilderFake()

    processed = asyncio.run(
        worker(context, repository, source, builder).execute(
            build_id=context.build_id, generation=context.generation
        )
    )

    assert processed is True
    assert repository.accepted == [context]
    assert repository.claims == [(context.build_id, context.generation, 1, "hub_managed")]
    assert source.calls == builder.calls == 1
    lease, result = repository.results[0]
    assert lease.expected_version == context.version
    assert result == {
        "outcome": "succeeded",
        "image_registry": "ghcr.io",
        "image_repository": "projects/p/repositories/r",
        "image_digest": "sha256:" + "b" * 64,
        "build_log": "Step 1/2\\nSuccessfully built image\\n",
    }


def test_worker_rejects_source_archive_for_a_different_revision():
    context = build_context()
    repository = ExecutionRepositoryFake()
    builder = BuilderFake()

    asyncio.run(
        worker(context, repository, SourceFake(revision="c" * 40), builder).execute(
            build_id=context.build_id, generation=context.generation
        )
    )

    assert builder.calls == 0
    assert repository.results[0][1] == {
        "outcome": "failed",
        "failure_code": "source_revision_mismatch",
        "retryable": False,
        "build_log": None,
    }


def test_worker_records_only_safe_typed_source_failures():
    context = build_context()
    repository = ExecutionRepositoryFake()
    source = SourceFake(error=ImageBuildSourceFailure("source_unavailable", retryable=True))

    asyncio.run(
        worker(context, repository, source, BuilderFake()).execute(
            build_id=context.build_id, generation=context.generation
        )
    )

    assert repository.results[0][1] == {
        "outcome": "failed",
        "failure_code": "source_unavailable",
        "retryable": True,
        "build_log": None,
    }


def test_worker_does_not_report_completion_when_fenced_finish_fails():
    context = build_context()
    repository = ExecutionRepositoryFake(finish_result=False)

    processed = asyncio.run(
        worker(context, repository, SourceFake(), BuilderFake()).execute(
            build_id=context.build_id, generation=context.generation
        )
    )

    assert processed is False
    assert repository.results[0][1]["outcome"] == "succeeded"


def test_worker_does_not_run_provider_without_a_current_execution_claim():
    context = build_context()
    repository = ExecutionRepositoryFake(claim=False)
    source = SourceFake()
    builder = BuilderFake()

    processed = asyncio.run(
        worker(context, repository, source, builder).execute(
            build_id=context.build_id, generation=context.generation
        )
    )

    assert processed is False
    assert source.calls == builder.calls == 0
    assert repository.results == []
