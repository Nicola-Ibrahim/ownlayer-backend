"""Execute accepted GitHub repository creation and publish a versioned result."""

import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from ownlayer_contracts.source_control import (
    PrivateRepositoryCreationResultMessage,
    create_private_repository,
    private_repository_creation_result,
)
from worker.errors import WorkerFailure
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import (
    ExternalSourceOperationExecution,
    GitHubInstallation,
)
from worker.providers.github.contracts import GitHubRepositoryPublisher, GitHubWriteAuthorization


class CreatePrivateRepositoryJob:
    def __init__(
        self,
        execution: ExternalSourceOperationExecution,
        github: GitHubRepositoryPublisher,
        authorization: GitHubWriteAuthorization,
        recovery: OutboxRecovery,
    ) -> None:
        self._execution = execution
        self._github = github
        self._authorization = authorization
        self._recovery = recovery

    async def execute(self, creation_id: UUID) -> bool:
        try:
            context = await self._execution.load_creation(creation_id)
        except WorkerFailure as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await self._recovery.rearm(
                    (create_private_repository(creation_id),), cooldown=timedelta(seconds=30)
                )
                return False
            await self._outcome_failed(creation_id, error.code)
            return False
        if context is None:
            return False
        installation = GitHubInstallation(context.installation_id)
        try:
            repository = await self._github.create_private_repository(
                installation,
                context.account_login,
                context.name,
                context.description,
                operation_id=context.creation_id,
            )
            if (
                not repository.private
                or repository.slug.partition("/")[0].casefold() != context.account_login.casefold()
            ):
                raise WorkerFailure(
                    "provider_repository_mismatch",
                    "GitHub returned a repository outside the connected account",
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
                    (create_private_repository(creation_id),), cooldown=timedelta(seconds=30)
                )
                return False
            await self._outcome_failed(creation_id, error.code)
            return False

        await self._recovery.enqueue(
            (
                private_repository_creation_result(
                    PrivateRepositoryCreationResultMessage(
                        creation_id=creation_id,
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

    async def _outcome_failed(self, creation_id: UUID, error_code: str) -> None:
        await self._recovery.enqueue(
            (
                private_repository_creation_result(
                    PrivateRepositoryCreationResultMessage(
                        creation_id=creation_id,
                        outcome="failed",
                        error_code=_safe_error_code(error_code),
                        occurred_at=datetime.now(UTC),
                    )
                ),
            )
        )


def _safe_error_code(value: str) -> str:
    return value if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value) else "provider_failure"
