import asyncio
import json
from io import BytesIO
from unittest.mock import AsyncMock
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from hub.domain.delivery.source_revision import SourceRevision
from ownlayer_contracts.source_control import (
    SourcePreparationExecutionContext,
    SourcePreparationResultMessage,
)
from worker.errors import WorkerFailure
from worker.jobs.source_control.contracts import ExternalSourceOperationExecution
from worker.jobs.source_control.prepare_source import PrepareSourceJob
from worker.providers.github.archive import ZipSourceArchiveInspector
from worker.providers.github.contracts import GitHubCommit, GitHubSourceArchive


def _archive() -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as source:
        source.writestr("repository-root/requirements.txt", "fastapi>=0.1\n")
    return output.getvalue()


def _scenario(archive_revision: str):
    preparation_id, project_id, repository_id = uuid4(), uuid4(), uuid4()
    context = SourcePreparationExecutionContext(
        preparation_id=preparation_id,
        generation=1,
        project_id=project_id,
        repository_id=repository_id,
        installation_id=456,
        repository_slug="acme/api",
        requested_ref="main",
    )
    execution = AsyncMock(spec=ExternalSourceOperationExecution)
    execution.load_preparation.return_value = context
    github = AsyncMock()
    github.resolve_commit.return_value = GitHubCommit(sha="a" * 40)
    github.get_source_archive.return_value = GitHubSourceArchive(
        SourceRevision(archive_revision), _archive()
    )
    recovery = AsyncMock()
    worker = PrepareSourceJob(execution, github, ZipSourceArchiveInspector(), recovery)
    return worker, execution, github, recovery, preparation_id, project_id


def test_source_preparation_worker_publishes_inspection_for_resolved_commit() -> None:
    worker, execution, github, recovery, preparation_id, project_id = _scenario("a" * 40)

    result = asyncio.run(
        worker.execute(preparation_id=preparation_id, generation=1, project_id=project_id)
    )

    assert result is True
    execution.load_preparation.assert_awaited_once()
    github.get_source_archive.assert_awaited_once()
    recovery.enqueue.assert_awaited_once()
    message = recovery.enqueue.await_args.args[0][0]
    assert message.topic.endswith("result.v1")
    assert message.payload["outcome"] == "succeeded"
    assert message.payload["inspection"]["commit_sha"] == "a" * 40


def test_source_preparation_worker_reports_mismatched_archive_commit() -> None:
    worker, _execution, _github, recovery, preparation_id, project_id = _scenario("b" * 40)

    result = asyncio.run(
        worker.execute(preparation_id=preparation_id, generation=1, project_id=project_id)
    )

    assert result is False
    recovery.enqueue.assert_awaited_once()
    message = recovery.enqueue.await_args.args[0][0]
    assert message.payload["outcome"] == "failed"
    assert message.payload["error_code"] == "source_revision_mismatch"


def test_source_preparation_worker_reports_retryable_provider_failure() -> None:
    worker, _execution, github, recovery, preparation_id, project_id = _scenario("a" * 40)
    github.resolve_commit.side_effect = WorkerFailure(
        "provider_unavailable", "GitHub timed out", kind="upstream_failure"
    )

    result = asyncio.run(
        worker.execute(preparation_id=preparation_id, generation=1, project_id=project_id)
    )

    assert result is False
    recovery.rearm.assert_not_awaited()
    recovery.enqueue.assert_awaited_once()
    message = SourcePreparationResultMessage.model_validate_json(
        json.dumps(recovery.enqueue.await_args.args[0][0].payload)
    )
    assert message.outcome == "failed"
    assert message.retryable is True
