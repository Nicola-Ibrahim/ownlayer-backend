import asyncio
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import AsyncMock
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from hub.application.interfaces.delivery import GitHubCommit
from hub.application.interfaces.source_control import GitHubInstallation
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.source_control.repository import RepositorySlug
from hub.domain.source_control.source_preparation import SourcePreparation
from hub.infra.source_control.archive import ZipSourceArchiveInspector
from worker.jobs.source_control.contracts import SourcePreparationClaim
from worker.jobs.source_control.prepare_source import PrepareSourceJob
from worker.providers.github.contracts import GitHubSourceArchive

NOW = datetime.now(UTC)


def _archive() -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as source:
        source.writestr("repository-root/requirements.txt", "fastapi>=0.1\n")
    return output.getvalue()


def _scenario(archive_revision: str):
    preparation = SourcePreparation.request(
        preparation_id=uuid4(),
        project_id=uuid4(),
        repository_id=uuid4(),
        requested_ref="main",
        now=NOW,
    ).claim(token=uuid4(), now=NOW, duration=timedelta(minutes=5))
    claim = SourcePreparationClaim(
        preparation,
        preparation.claim_token,  # type: ignore[arg-type]
        RepositorySlug("acme/api"),
        GitHubInstallation(installation_id=456),
    )
    queue = AsyncMock()
    queue.claim_candidate.return_value = claim
    queue.persist_transition.return_value = True
    github = AsyncMock()
    github.resolve_commit.return_value = GitHubCommit(sha="a" * 40)
    github.get_source_archive.return_value = GitHubSourceArchive(
        SourceRevision(archive_revision), _archive()
    )
    worker = PrepareSourceJob(queue, github, ZipSourceArchiveInspector())
    return worker, queue, github, claim


def test_source_preparation_worker_persists_inspection_for_resolved_commit():
    worker, queue, github, claim = _scenario("a" * 40)

    result = asyncio.run(worker.execute(preparation_id=claim.preparation.id, generation=1))

    assert result is True
    queue.persist_transition.assert_awaited_once()
    updated = queue.persist_transition.await_args.kwargs["updated"]
    assert updated.result is not None
    assert updated.result.source_revision.commit_sha == "a" * 40
    github.get_source_archive.assert_awaited_once()


def test_source_preparation_worker_rejects_archive_for_a_different_commit():
    worker, queue, _github, claim = _scenario("b" * 40)

    result = asyncio.run(worker.execute(preparation_id=claim.preparation.id, generation=1))

    assert result is True
    queue.persist_transition.assert_awaited_once()
    updated = queue.persist_transition.await_args.kwargs["updated"]
    assert updated.result is None
    assert updated.failure_code == "source_revision_mismatch"
