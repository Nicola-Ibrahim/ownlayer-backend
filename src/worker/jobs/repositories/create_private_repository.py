"""Run an accepted private GitHub repository creation."""

from typing import cast
from uuid import NAMESPACE_URL, UUID, uuid5

from dishka import AsyncContainer

from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    PrivateRepositoryCreationRepository,
    SourceControlConnectionRepository,
)
from hub.application.messages.source_control import (
    PrivateRepositoryCreationRequested,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.repository_association import associate_repository
from hub.domain.source_control.connection import SourceControlConnection
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from shared.infra.action import execute_in_action
from worker.jobs.source_control.common import rearm, safe_error_code, same_connection
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubRepositoryPublisher, GitHubWriteAuthorization


class CreatePrivateRepositoryJob:
    def __init__(
        self,
        container: AsyncContainer,
        github: GitHubRepositoryPublisher,
        authorization: GitHubWriteAuthorization,
    ) -> None:
        self._container = container
        self._github = github
        self._authorization = authorization

    async def execute(self, creation_id: UUID) -> bool:
        async def load(
            action: AsyncContainer,
        ) -> tuple[PrivateRepositoryCreation, SourceControlConnection | None] | None:
            creations = await action.get(PrivateRepositoryCreationRepository)
            creation = await creations.get(creation_id)
            if creation is None or creation.status is not RepositoryCreationStatus.PENDING:
                return None
            connections = await action.get(SourceControlConnectionRepository)
            connection = await connections.get_source_control_connection(
                project_id=creation.project_id, connector_id=creation.connector_id
            )
            return creation, connection

        context = await execute_in_action(self._container, load)
        if context is None:
            return False
        creation, connection = context
        if not same_connection(creation, connection):
            await self._fail_creation(creation, "connector_disconnected")
            return False
        assert connection is not None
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
                raise HubApplicationError(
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
                raise HubApplicationError(
                    "github_repository_access_denied",
                    "The GitHub user who authorized this connection cannot write "
                    "to this repository",
                    kind="forbidden",
                )
        except HubApplicationError as error:
            if error.kind in {"unavailable", "upstream_failure"}:
                await rearm(self._container, PrivateRepositoryCreationRequested(creation.id))
                return False
            await self._fail_creation(creation, safe_error_code(error.code))
            return False
        candidate = connection.connect_repository(
            repository_id=uuid5(NAMESPACE_URL, f"developers-hub:repository:{creation.id}"),
            provider_repository_id=repository.provider_repository_id,
            slug=repository.slug,
            web_url=repository.web_url,
            default_branch=repository.default_branch,
        )

        async def persist(action: AsyncContainer) -> bool:
            creations = await action.get(PrivateRepositoryCreationRepository)
            current = await creations.get(creation.id)
            if current is None or current.status is not RepositoryCreationStatus.PENDING:
                return False
            connections = await action.get(SourceControlConnectionRepository)
            repositories = await action.get(ConnectedRepositoryStore)
            fresh_connection = await connections.get_source_control_connection(
                project_id=creation.project_id,
                connector_id=creation.connector_id,
                for_update=True,
            )
            if not same_connection(creation, fresh_connection):
                failed = current.fail(error_code="connector_disconnected")
                return cast(
                    bool,
                    await creations.save(failed, expected=RepositoryCreationStatus.PENDING),
                )
            await associate_repository(
                connections,
                repositories,
                candidate,
                allow_existing=True,
                conflict_message="Created GitHub repository is already connected to this project",
            )
            completed = current.succeed(
                provider_repository_id=repository.provider_repository_id,
                slug=repository.slug,
                web_url=repository.web_url,
                default_branch=repository.default_branch,
            )
            return cast(
                bool,
                await creations.save(completed, expected=RepositoryCreationStatus.PENDING),
            )

        return await execute_in_action(self._container, persist)

    async def _fail_creation(self, creation: PrivateRepositoryCreation, error_code: str) -> None:
        async def persist(action: AsyncContainer) -> None:
            creations = await action.get(PrivateRepositoryCreationRepository)
            current = await creations.get(creation.id)
            if current is not None and current.status is RepositoryCreationStatus.PENDING:
                await creations.save(current.fail(error_code=error_code), expected=current.status)

        await execute_in_action(self._container, persist)
