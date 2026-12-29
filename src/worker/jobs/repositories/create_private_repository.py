"""Execute an accepted private GitHub repository creation."""

from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from shared.contracts.hub.source_control import PrivateRepositoryCreationRequested
from worker.errors import WorkerFailure
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.common import safe_error_code, same_connection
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
        context = await self._execution.load_creation(creation_id)
        if context is None or context.operation.status is not RepositoryCreationStatus.PENDING:
            return False
        creation, connection = context.operation, context.connection
        if not same_connection(creation, connection):
            await self._fail_creation(creation, "connector_disconnected")
            return False
        installation = GitHubInstallation(creation.installation_id)
        try:
            repository = await self._github.create_private_repository(
                installation,
                creation.account_login,
                creation.name,
                creation.description,
                operation_id=creation.id,
            )
            if (
                not repository.private
                or repository.slug.partition("/")[0].casefold() != creation.account_login.casefold()
            ):
                raise WorkerFailure(
                    "provider_repository_mismatch",
                    "GitHub returned a repository outside the connected account",
                    kind="conflict",
                )
            if not await self._authorization.has_repository_write_access(
                installation,
                repository.slug,
                creation.github_user_id,
                creation.github_user_login,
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
                    (PrivateRepositoryCreationRequested(creation.id),),
                    cooldown=timedelta(seconds=30),
                )
                return False
            await self._fail_creation(creation, safe_error_code(error.code))
            return False

        assert connection is not None
        candidate = connection.connect_repository(
            repository_id=uuid5(NAMESPACE_URL, f"developers-hub:repository:{creation.id}"),
            provider_repository_id=repository.provider_repository_id,
            slug=repository.slug,
            web_url=repository.web_url,
            default_branch=repository.default_branch,
        )
        completed = creation.succeed(
            provider_repository_id=repository.provider_repository_id,
            slug=repository.slug,
            web_url=repository.web_url,
            default_branch=repository.default_branch,
        )
        return await self._execution.complete_creation(
            expected=creation, completed=completed, candidate=candidate
        )

    async def _fail_creation(self, creation: PrivateRepositoryCreation, error_code: str) -> None:
        await self._execution.fail_creation(
            expected=creation,
            failed=creation.fail(error_code=error_code),
        )
