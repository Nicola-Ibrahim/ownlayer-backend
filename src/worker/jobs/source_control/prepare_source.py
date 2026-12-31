"""Inspect an immutable GitHub source revision and publish its result."""

import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from hub.domain.delivery.source_revision import SourceRevision
from ownlayer_contracts.source_control import (
    SourcePreparationResultMessage,
    prepare_source,
    source_preparation_result,
)
from worker.errors import WorkerFailure
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import (
    ExternalSourceOperationExecution,
    GitHubInstallation,
    SourceArchiveInspector,
)
from worker.jobs.source_control.inspection import inspect_source_archive
from worker.providers.github.contracts import GitHubSourceProvider


class PrepareSourceJob:
    def __init__(
        self,
        execution: ExternalSourceOperationExecution,
        github: GitHubSourceProvider,
        inspector: SourceArchiveInspector,
        recovery: OutboxRecovery,
    ) -> None:
        self._execution = execution
        self._github = github
        self._inspector = inspector
        self._recovery = recovery

    async def execute(self, *, preparation_id: UUID, generation: int, project_id: UUID) -> bool:
        try:
            context = await self._execution.load_preparation(
                preparation_id=preparation_id,
                project_id=project_id,
                generation=generation,
            )
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._rearm(preparation_id, generation, project_id)
                return False
            await self._publish_failure(
                preparation_id, project_id, generation, error.code, retryable=False
            )
            return False
        if context is None:
            return False

        try:
            credential = GitHubInstallation(context.installation_id)
            commit = await self._github.resolve_commit(
                credential, context.repository_slug, context.requested_ref
            )
            archive = await self._github.get_source_archive(
                credential, context.repository_slug, SourceRevision(commit.sha)
            )
            if archive.source_revision.commit_sha != commit.sha:
                raise WorkerFailure(
                    "source_revision_mismatch",
                    "GitHub archive did not match the resolved immutable commit",
                    kind="conflict",
                )
            inspection = await inspect_source_archive(
                self._inspector,
                archive.content,
                commit.sha,
                requested_application_module=context.application_module,
                requested_dependency_manifest_path=context.dependency_manifest_path,
            )
        except WorkerFailure as error:
            retryable = error.kind in {"unavailable", "upstream_failure"}
            await self._publish_failure(
                preparation_id, project_id, generation, error.code, retryable=retryable
            )
            return False
        except Exception:
            await self._publish_failure(
                preparation_id,
                project_id,
                generation,
                "source_preparation_failed",
                retryable=True,
            )
            return False

        await self._recovery.enqueue(
            (
                source_preparation_result(
                    SourcePreparationResultMessage(
                        preparation_id=preparation_id,
                        project_id=project_id,
                        generation=generation,
                        outcome="succeeded",
                        occurred_at=datetime.now(UTC),
                        inspection=inspection,
                    )
                ),
            )
        )
        return True

    async def _publish_failure(
        self,
        preparation_id: UUID,
        project_id: UUID,
        generation: int,
        error_code: str,
        *,
        retryable: bool,
    ) -> None:
        code = (
            error_code if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", error_code) else "provider_failure"
        )
        await self._recovery.enqueue(
            (
                source_preparation_result(
                    SourcePreparationResultMessage(
                        preparation_id=preparation_id,
                        project_id=project_id,
                        generation=generation,
                        outcome="failed",
                        occurred_at=datetime.now(UTC),
                        error_code=code,
                        retryable=retryable,
                    )
                ),
            )
        )

    async def _rearm(self, preparation_id: UUID, generation: int, project_id: UUID) -> None:
        await self._recovery.rearm(
            (prepare_source(preparation_id, generation, project_id),),
            cooldown=timedelta(seconds=30),
        )
