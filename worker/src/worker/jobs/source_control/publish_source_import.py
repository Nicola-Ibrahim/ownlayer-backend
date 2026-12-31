"""Publish an accepted source archive and report the provider outcome."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from ownlayer_contracts.source_control import (
    SourceImportFileReview,
    SourceImportResultMessage,
    SourceImportReviewRequest,
    import_source,
    source_import_result,
)
from worker.errors import WorkerFailure
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import (
    ExternalSourceOperationExecution,
    GitHubInstallation,
    SourceArchiveContent,
    SourceArchiveInspector,
)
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
        try:
            context = await self._execution.load_import(import_id)
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._recovery.rearm(
                    (import_source(import_id),), cooldown=timedelta(seconds=30)
                )
                return False
            await self._outcome_failed(import_id, error.code)
            return False
        if context is None:
            return False
        archive = bytes(context.archive)
        installation = GitHubInstallation(context.installation_id)
        try:
            inspection = await asyncio.to_thread(self._inspector.inspect, archive)
            if inspection.sha256 != context.archive_sha256:
                raise WorkerFailure(
                    "source_archive_changed",
                    "Staged source archive digest changed",
                    kind="conflict",
                )
            reviewed = await self._execution.review_import_files(
                SourceImportReviewRequest(
                    import_id=context.import_id,
                    archive_sha256=context.archive_sha256,
                    files=tuple(
                        SourceImportFileReview(path=item.path, warnings=item.warnings)
                        for item in inspection.files
                    ),
                )
            )
            paths = frozenset(reviewed.paths)
            if not paths <= {item.path for item in inspection.files}:
                raise WorkerFailure(
                    "source_import_review_invalid",
                    "Backend returned paths outside the inspected archive",
                    kind="conflict",
                )
            inspected_files = await asyncio.to_thread(self._inspector.read_files, archive, paths)
            files = tuple(
                SourceArchiveContent(
                    path=item.path, content=item.content, executable=item.executable
                )
                for item in inspected_files
            )
            repository = await self._github.import_private_repository(
                installation,
                account=context.account_login,
                name=context.repository_name,
                description=context.description,
                import_id=context.import_id,
                archive_sha256=context.archive_sha256,
                files=files,
            )
            if (
                not repository.private
                or repository.slug.partition("/")[0].casefold() != context.account_login.casefold()
            ):
                raise WorkerFailure(
                    "provider_repository_mismatch",
                    "GitHub returned an unexpected repository",
                    kind="conflict",
                )
            if not await self._authorization.has_repository_write_access(
                installation,
                repository.slug,
                context.github_user_id,
                context.github_user_login,
            ):
                raise WorkerFailure(
                    "github_repository_access_denied",
                    "The GitHub authorizing user cannot write to this repository",
                    kind="forbidden",
                )
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._recovery.rearm(
                    (import_source(import_id),), cooldown=timedelta(seconds=30)
                )
                return False
            await self._outcome_failed(import_id, error.code)
            return False

        await self._recovery.enqueue(
            (
                source_import_result(
                    SourceImportResultMessage(
                        import_id=import_id,
                        outcome="succeeded",
                        provider_repository_id=repository.provider_repository_id,
                        slug=repository.slug,
                        web_url=repository.web_url,
                        default_branch=repository.default_branch,
                        occurred_at=datetime.now(UTC),
                    )
                ),
            )
        )
        return True

    async def _outcome_failed(self, import_id: UUID, error_code: str) -> None:
        await self._recovery.enqueue(
            (
                source_import_result(
                    SourceImportResultMessage(
                        import_id=import_id,
                        outcome="failed",
                        error_code=_safe_error_code(error_code),
                        occurred_at=datetime.now(UTC),
                    )
                ),
            )
        )


def _safe_error_code(value: str) -> str:
    return value if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value) else "provider_failure"
