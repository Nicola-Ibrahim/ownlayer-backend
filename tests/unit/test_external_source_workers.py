import asyncio
import hashlib
import json
from base64 import b64encode
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

from hub.application.interfaces.source_control import GitHubRepository
from migrations.metadata import registered_metadata
from ownlayer_contracts.source_control import (
    PrivateRepositoryCreationExecutionContext,
    PrivateRepositoryCreationResultMessage,
    SourceImportExecutionContext,
    SourceImportResultMessage,
    SourceImportReviewResult,
    create_private_repository,
)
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


def test_source_control_business_records_remain_backend_owned():
    metadata = registered_metadata()

    assert {
        "private_repository_creations",
        "source_imports",
        "source_import_archives",
    } <= set(metadata.tables)


def test_worker_execution_tables_are_registered_in_canonical_migration_metadata():
    from worker.persistence.base import WorkerBase
    from worker.persistence.deployment_execution import DeploymentExecutionRow
    from worker.persistence.image_build_execution import ImageBuildExecutionRow
    from worker.persistence.resource_execution_models import ResourceExecutionRow
    from worker.persistence.server_configuration import ServerConfigurationExecutionRow
    from worker.persistence.server_verification import ServerVerificationExecutionRow
    from worker.persistence.terraform_execution import TerraformExecutionRow

    _ = (
        ImageBuildExecutionRow,
        DeploymentExecutionRow,
        ResourceExecutionRow,
        ServerConfigurationExecutionRow,
        ServerVerificationExecutionRow,
        TerraformExecutionRow,
    )
    worker_tables = {
        "worker_image_build_executions",
        "worker_deployment_executions",
        "worker_resource_executions",
        "server_configuration_executions",
        "server_verification_executions",
        "terraform_executions",
    }

    canonical = registered_metadata()
    assert worker_tables <= set(canonical.tables)
    assert set(WorkerBase.metadata.tables) <= set(canonical.tables)

    def signature(table):
        columns = tuple(
            (
                column.name,
                str(column.type),
                column.nullable,
                column.primary_key,
                None if column.server_default is None else str(column.server_default.arg),
            )
            for column in table.columns
        )
        constraints = tuple(
            sorted(
                (constraint.name, " ".join(str(constraint.sqltext).split()))
                for constraint in table.constraints
                if hasattr(constraint, "sqltext")
            )
        )
        primary_key = (table.primary_key.name, tuple(column.name for column in table.primary_key))
        indexes = tuple(
            sorted(
                (
                    index.name,
                    tuple(column.name for column in index.columns),
                    index.unique,
                    None
                    if index.dialect_options["postgresql"].get("where") is None
                    else " ".join(str(index.dialect_options["postgresql"]["where"]).split()),
                )
                for index in table.indexes
            )
        )
        return columns, constraints, primary_key, indexes

    for name in WorkerBase.metadata.tables:
        assert signature(WorkerBase.metadata.tables[name]) == signature(canonical.tables[name])


def _repository() -> GitHubRepository:
    return GitHubRepository(
        provider_repository_id="1234",
        slug="customer/sample",
        web_url="https://github.com/customer/sample",
        default_branch="main",
        private=True,
    )


def _creation_context() -> PrivateRepositoryCreationExecutionContext:
    return PrivateRepositoryCreationExecutionContext(
        creation_id=uuid4(),
        project_id=uuid4(),
        connector_id=uuid4(),
        installation_id=456,
        account_login="customer",
        github_user_id=987654,
        github_user_login="octocat",
        name="sample",
        description="sample repository",
    )


def _creation_worker(context, provider, authorization):
    class Execution:
        async def load_creation(self, creation_id):
            return context if creation_id == context.creation_id else None

    recovery = AsyncMock(spec=OutboxRecovery)
    worker = CreatePrivateRepositoryJob(Execution(), provider, authorization, recovery)
    return worker, recovery


def _result_message(recovery, model):
    execution_message = recovery.enqueue.await_args.args[0][0]
    return (
        model.model_validate_json(json.dumps(execution_message.payload)),
        execution_message,
    )


def test_repository_creation_publishes_versioned_result_and_is_duplicate_safe():
    context = _creation_context()
    provider = AsyncMock(spec=GitHubRepositoryPublisher)
    provider.create_private_repository.return_value = _repository()
    provider.create_private_repository.return_value = _repository()
    authorization = AsyncMock(spec=GitHubWriteAuthorization)
    authorization.has_repository_write_access.return_value = True
    worker, recovery = _creation_worker(context, provider, authorization)

    assert asyncio.run(worker.execute(context.creation_id))
    result, execution_message = _result_message(recovery, PrivateRepositoryCreationResultMessage)
    assert result.outcome == "succeeded"
    assert result.provider_repository_id == "1234"
    provider.create_private_repository.assert_awaited_once_with(
        provider.create_private_repository.await_args.args[0],
        "customer",
        "sample",
        "sample repository",
        operation_id=context.creation_id,
    )

    assert asyncio.run(worker.execute(context.creation_id))
    assert provider.create_private_repository.await_count == 2
    second_result, second_message = _result_message(
        recovery, PrivateRepositoryCreationResultMessage
    )
    assert second_result.provider_repository_id == result.provider_repository_id
    assert second_message.message_id == execution_message.message_id


def test_repository_creation_rearms_provider_timeout_without_reporting_failure():
    context = _creation_context()
    provider = AsyncMock(spec=GitHubRepositoryPublisher)
    provider.create_private_repository.side_effect = WorkerFailure(
        "provider_unavailable", "GitHub timed out", kind="upstream_failure"
    )
    authorization = AsyncMock(spec=GitHubWriteAuthorization)
    worker, recovery = _creation_worker(context, provider, authorization)

    assert not asyncio.run(worker.execute(context.creation_id))
    recovery.rearm.assert_awaited_once_with(
        (create_private_repository(context.creation_id),), cooldown=timedelta(seconds=30)
    )
    recovery.enqueue.assert_not_awaited()


def test_repository_creation_reports_revoked_provider_access_as_failure():
    context = _creation_context()
    provider = AsyncMock(spec=GitHubRepositoryPublisher)
    provider.create_private_repository.return_value = _repository()
    authorization = AsyncMock(spec=GitHubWriteAuthorization)
    authorization.has_repository_write_access.return_value = False
    worker, recovery = _creation_worker(context, provider, authorization)

    assert not asyncio.run(worker.execute(context.creation_id))
    result, _ = _result_message(recovery, PrivateRepositoryCreationResultMessage)
    assert result.outcome == "failed"
    assert result.error_code == "github_repository_access_denied"
    provider.create_private_repository.assert_awaited_once()


def test_source_import_publishes_result_without_backend_persistence_access():
    archive = b"durably-staged-source-archive"
    context = SourceImportExecutionContext(
        import_id=uuid4(),
        project_id=uuid4(),
        connector_id=uuid4(),
        installation_id=456,
        account_login="customer",
        github_user_id=987654,
        github_user_login="octocat",
        archive_sha256=hashlib.sha256(archive).hexdigest(),
        repository_name="sample",
        description="sample repository",
        archive=b64encode(archive),
    )
    inspection = SourceArchiveInspection(
        sha256=context.archive_sha256,
        expanded_size_bytes=4,
        files=(SourceArchiveFile("main.py", 4, "a" * 64, ()),),
    )

    class Inspector:
        def inspect(self, value):
            assert value == archive
            return inspection

        def read_files(self, value, paths):
            assert value == archive
            assert paths == frozenset({"main.py"})
            return (SourceArchiveContent("main.py", b"safe"),)

    class Execution:
        async def load_import(self, import_id):
            return context if import_id == context.import_id else None

        async def review_import_files(self, request):
            assert request.import_id == context.import_id
            assert request.archive_sha256 == context.archive_sha256
            return SourceImportReviewResult(paths=("main.py",))

    provider = AsyncMock(spec=GitHubRepositoryPublisher)
    provider.import_private_repository.return_value = _repository()
    authorization = AsyncMock(spec=GitHubWriteAuthorization)
    authorization.has_repository_write_access.return_value = True
    recovery = AsyncMock(spec=OutboxRecovery)
    worker = PublishSourceImportJob(Execution(), provider, authorization, Inspector(), recovery)

    assert asyncio.run(worker.execute(context.import_id))
    result, _ = _result_message(recovery, SourceImportResultMessage)
    assert result.outcome == "succeeded"
    assert result.provider_repository_id == "1234"
    provider.import_private_repository.assert_awaited_once()
    assert provider.import_private_repository.await_args.kwargs["import_id"] == context.import_id
    assert provider.import_private_repository.await_args.kwargs["archive_sha256"] == (
        context.archive_sha256
    )
