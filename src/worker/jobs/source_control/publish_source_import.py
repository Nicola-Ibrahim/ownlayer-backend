"""Publish an approved source archive to a private GitHub repository."""

import asyncio
from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from hub.domain.source_control.source_import import SourceImport, SourceImportStatus
from shared.contracts.hub.source_control import SourceImportRequested
from shared.contracts.source_archive import SourceArchiveContent
from worker.errors import WorkerFailure
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.common import safe_error_code, same_connection
from worker.jobs.source_control.contracts import (
    ExternalSourceOperationExecution,
    GitHubInstallation,
    SourceArchiveInspector,
)
from worker.jobs.source_control.inspection import select_source_import_paths
from worker.providers.github.contracts import GitHubRepositoryPublisher, GitHubWriteAuthorization


class PublishSourceImportJob:
    def __init__(
        self,
        execution: ExternalSourceOperationExecution,
        github: GitHubRepositoryPublisher,
        authorization: GitHubWriteAuthorization,
        inspector: SourceArchiveInspector,
        recovery: OutboxRecovery,
    ) -> None:
        self._execution = execution
        self._github = github
        self._authorization = authorization
        self._inspector = inspector
        self._recovery = recovery

    async def execute(self, import_id: UUID) -> bool:
        context = await self._execution.load_import(import_id)
        if context is None or context.operation.status is not SourceImportStatus.PENDING:
            return False
        source_import, archive, connection = context.operation, context.archive, context.connection
        if not same_connection(source_import, connection):
            await self._fail_import(source_import, "connector_disconnected")
            return False

        try:
            inspection = await asyncio.to_thread(self._inspector.inspect, archive)
            if inspection.sha256 != source_import.archive_sha256:
                raise WorkerFailure(
                    "source_archive_changed",
                    "Staged source archive digest changed",
                    kind="conflict",
                )
            paths = select_source_import_paths(
                inspection, source_import.exclude_paths, source_import.approved_warning_paths
            )
            inspected_files = await asyncio.to_thread(self._inspector.read_files, archive, paths)
            files = tuple(
                SourceArchiveContent(
                    path=item.path, content=item.content, executable=item.executable
                )
                for item in inspected_files
            )
            repository = await self._github.import_private_repository(
                GitHubInstallation(source_import.installation_id),
                account=source_import.account_login,
                name=source_import.repository_name,
                description=source_import.description,
                import_id=source_import.id,
                archive_sha256=source_import.archive_sha256,
                files=files,
            )
            if (
                not repository.private
                or repository.slug.partition("/")[0].casefold()
                != source_import.account_login.casefold()
            ):
                raise WorkerFailure(
                    "provider_repository_mismatch",
                    "GitHub returned an unexpected repository",
                    kind="conflict",
                )
            if not await self._authorization.has_repository_write_access(
                GitHubInstallation(source_import.installation_id),
                repository.slug,
                source_import.github_user_id,
                source_import.github_user_login,
            ):
                raise WorkerFailure(
                    "github_repository_access_denied",
                    "The GitHub user who authorized this connection cannot write "
                    "to this repository",
                    kind="forbidden",
                )
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._recovery.rearm(
                    (SourceImportRequested(source_import.id),),
                    cooldown=timedelta(seconds=30),
                )
                return False
            await self._fail_import(source_import, safe_error_code(error.code))
            return False

        assert connection is not None
        candidate = connection.connect_repository(
            repository_id=uuid5(
                NAMESPACE_URL, f"developers-hub:source-import-repository:{source_import.id}"
            ),
            provider_repository_id=repository.provider_repository_id,
            slug=repository.slug,
            web_url=repository.web_url,
            default_branch=repository.default_branch,
        )
        completed = source_import.succeed(
            repository_id=candidate.id,
            provider_repository_id=repository.provider_repository_id,
            slug=repository.slug,
            web_url=repository.web_url,
            default_branch=repository.default_branch,
        )
        return await self._execution.complete_import(
            expected=source_import, completed=completed, candidate=candidate
        )

    async def _fail_import(self, source_import: SourceImport, error_code: str) -> None:
        await self._execution.fail_import(
            expected=source_import,
            failed=source_import.fail(error_code=error_code),
        )
