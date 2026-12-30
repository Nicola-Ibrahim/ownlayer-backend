import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

from hub.application.interfaces.source_control import GitHubRepository
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus
from migrations.metadata import registered_metadata
from ownlayer_contracts.source_control import (
    create_private_repository,
)
from shared.unit_of_work import UnitOfWork
from worker.errors import WorkerFailure
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.repositories.create_private_repository import CreatePrivateRepositoryJob
from worker.jobs.source_control.contracts import (
    SourceArchiveContent,
    SourceArchiveFile,
    SourceArchiveInspection,
)
from worker.jobs.source_control.publish_source_import import PublishSourceImportJob
from worker.providers.github.contracts import GitHubRepositoryPublisher, GitHubWriteAuthorization

NOW = datetime(2026, 12, 28, tzinfo=UTC)


def test_durable_source_operation_models_are_registered_for_migrations():
    metadata = registered_metadata()

    assert {
        "private_repository_creations",
        "source_imports",
        "source_import_archives",
    } <= set(metadata.tables)
    assert {
        constraint.name
        for constraint in metadata.tables["private_repository_creations"].constraints
    } >= {
        "ck_private_repository_creations_status_value",
        "ck_private_repository_creations_result_state",
    }
    assert {constraint.name for constraint in metadata.tables["source_imports"].constraints} >= {
        "ck_source_imports_status_value",
        "ck_source_imports_archive_size",
        "ck_source_imports_result_state",
    }


class _ActionContainer:
    def __init__(self, providers):
        self.providers = providers

    def __call__(self, *, scope=None, context=None):
        del scope, context
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, dependency):
        if dependency is UnitOfWork:
            return _ImmediateUnitOfWork()
        return self.providers[dependency]


class _ImmediateUnitOfWork:
    async def run(self, action):
        return await action()


def _connection(operation):
    return SourceControlConnection(
        operation.connector_id,
        operation.project_id,
        SourceControlProvider.GITHUB,
        operation.account_login,
        uuid4(),
        installation_id=operation.installation_id,
        account_id=789,
        github_user_id=operation.github_user_id,
        github_user_login=operation.github_user_login,
    )


def _repository() -> GitHubRepository:
    return GitHubRepository(
        provider_repository_id="1234",
        slug="customer/sample",
        web_url="https://github.com/customer/sample",
        default_branch="main",
        private=True,
    )


def _creation() -> PrivateRepositoryCreation:
    return PrivateRepositoryCreation(
        id=uuid4(),
        project_id=uuid4(),
        connector_id=uuid4(),
        requested_by=uuid4(),
        installation_id=456,
        account_login="customer",
        github_user_id=987654,
        github_user_login="octocat",
        name="sample",
        description="sample repository",
    )


def _creation_worker(creation, provider, authorization, *, save_results=(True,)):
    save_iter = iter(save_results)

    class Execution:
        current = creation

        async def load_creation(self, creation_id):
            if creation_id != self.current.id:
                return None
            from worker.jobs.source_control.contracts import PrivateRepositoryCreationContext

            return PrivateRepositoryCreationContext(self.current, _connection(self.current))

        async def complete_creation(self, *, expected, completed, candidate):
            del candidate
            if self.current != expected:
                return False
            saved = next(save_iter)
            if saved:
                self.current = completed
            return saved

        async def fail_creation(self, *, expected, failed):
            if self.current != expected:
                return False
            self.current = failed
            return True

    execution = Execution()
    outbox = AsyncMock(spec=OutboxRecovery)
    worker = CreatePrivateRepositoryJob(execution, provider, authorization, outbox)
    return worker, execution, outbox, lambda: execution.current


def test_private_repository_worker_persists_provider_result_and_ignores_duplicate_delivery():
    creation = _creation()
    provider = AsyncMock(spec=GitHubRepositoryPublisher)
    provider.create_private_repository.return_value = _repository()
    authorization = AsyncMock(spec=GitHubWriteAuthorization)
    authorization.has_repository_write_access.return_value = True

    worker, execution, _outbox, current = _creation_worker(creation, provider, authorization)

    assert asyncio.run(worker.execute(creation.id))
    assert current().status is RepositoryCreationStatus.SUCCEEDED
    assert current().provider_repository_id == "1234"
    provider.create_private_repository.assert_awaited_once_with(
        provider.create_private_repository.await_args.args[0],
        "customer",
        "sample",
        "sample repository",
        operation_id=creation.id,
    )

    assert not asyncio.run(worker.execute(creation.id))
    assert provider.create_private_repository.await_count == 1
    assert execution.current.status is RepositoryCreationStatus.SUCCEEDED


def test_private_repository_worker_rearms_provider_timeout_without_failing_operation():
    creation = _creation()
    provider = AsyncMock(spec=GitHubRepositoryPublisher)
    provider.create_private_repository.side_effect = WorkerFailure(
        "provider_unavailable", "GitHub timed out", kind="upstream_failure"
    )
    authorization = AsyncMock(spec=GitHubWriteAuthorization)
    worker, execution, outbox, current = _creation_worker(creation, provider, authorization)

    assert not asyncio.run(worker.execute(creation.id))
    assert current().status is RepositoryCreationStatus.PENDING
    outbox.rearm.assert_awaited_once()
    assert outbox.rearm.await_args.args[0] == (create_private_repository(creation.id),)
    assert outbox.rearm.await_args.kwargs == {"cooldown": timedelta(seconds=30)}
    assert execution.current.status is RepositoryCreationStatus.PENDING


def test_interrupted_private_repository_worker_leaves_operation_pending_for_recovery():
    creation = _creation()
    provider = AsyncMock(spec=GitHubRepositoryPublisher)
    provider.create_private_repository.side_effect = asyncio.CancelledError
    authorization = AsyncMock(spec=GitHubWriteAuthorization)
    worker, execution, _outbox, current = _creation_worker(creation, provider, authorization)

    try:
        asyncio.run(worker.execute(creation.id))
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("Worker cancellation must propagate to TaskIQ")

    assert current().status is RepositoryCreationStatus.PENDING
    assert execution.current.status is RepositoryCreationStatus.PENDING


def test_private_repository_worker_reconciles_provider_success_after_local_save_failure():
    creation = _creation()
    provider = AsyncMock(spec=GitHubRepositoryPublisher)
    provider.create_private_repository.return_value = _repository()
    authorization = AsyncMock(spec=GitHubWriteAuthorization)
    authorization.has_repository_write_access.return_value = True

    worker, _execution, _outbox, current = _creation_worker(
        creation, provider, authorization, save_results=(False, True)
    )

    assert not asyncio.run(worker.execute(creation.id))
    assert current().status is RepositoryCreationStatus.PENDING
    assert asyncio.run(worker.execute(creation.id))
    assert current().status is RepositoryCreationStatus.SUCCEEDED
    assert provider.create_private_repository.await_count == 2
    operation_ids = {
        call.kwargs["operation_id"] for call in provider.create_private_repository.await_args_list
    }
    assert operation_ids == {creation.id}


def test_source_import_worker_reads_durable_archive_and_persists_actual_result():
    archive = b"durably-staged-source-archive"
    source_import = SourceImport(
        id=uuid4(),
        project_id=uuid4(),
        connector_id=uuid4(),
        requested_by=uuid4(),
        installation_id=456,
        account_login="customer",
        github_user_id=987654,
        github_user_login="octocat",
        archive_sha256=hashlib.sha256(archive).hexdigest(),
        repository_name="sample",
        description="sample repository",
        exclude_paths=(),
        approved_warning_paths=(),
    )
    inspection = SourceArchiveInspection(
        sha256=source_import.archive_sha256,
        expanded_size_bytes=4,
        files=(SourceArchiveFile("main.py", 4, "a" * 64, ()),),
    )

    class _Inspector:
        def inspect(self, value):
            assert value == archive
            return inspection

        def read_files(self, value, paths):
            assert value == archive
            assert paths == frozenset({"main.py"})
            return (SourceArchiveContent("main.py", b"safe"),)

    provider = AsyncMock(spec=GitHubRepositoryPublisher)
    provider.import_private_repository.return_value = _repository()
    authorization = AsyncMock(spec=GitHubWriteAuthorization)
    authorization.has_repository_write_access.return_value = True

    from worker.jobs.source_control.contracts import SourceImportContext

    class Execution:
        def __init__(self) -> None:
            self.operation = source_import
            self.archive = archive

        async def load_import(self, import_id):
            if import_id != self.operation.id or self.archive is None:
                return None
            return SourceImportContext(self.operation, self.archive, _connection(self.operation))

        async def complete_import(self, *, expected, completed, candidate):
            del candidate
            if self.operation != expected:
                return False
            self.operation = completed
            self.archive = None
            return True

        async def fail_import(self, *, expected, failed):
            if self.operation != expected:
                return False
            self.operation = failed
            self.archive = None
            return True

    execution = Execution()
    recovery = AsyncMock(spec=OutboxRecovery)
    worker = PublishSourceImportJob(execution, provider, authorization, _Inspector(), recovery)

    assert asyncio.run(worker.execute(source_import.id))
    assert execution.operation.status is SourceImportStatus.SUCCEEDED
    assert execution.operation.provider_repository_id == "1234"
    assert execution.operation.repository_id is not None
    provider.import_private_repository.assert_awaited_once()
    assert provider.import_private_repository.await_args.kwargs["import_id"] == source_import.id
    assert provider.import_private_repository.await_args.kwargs["archive_sha256"] == (
        source_import.archive_sha256
    )
    assert execution.archive is None
    assert not asyncio.run(worker.execute(source_import.id))
    assert provider.import_private_repository.await_count == 1
