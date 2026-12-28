"""Resolve GitHub repository access through short-lived ACTION transactions."""

from typing import Any
from uuid import UUID

from dishka import AsyncContainer

from hub.application.interfaces.source_control import (
    AvailableGitHubRepositoriesAccess,
    ConnectedRepositoryRepository,
    GitHubConnectionAccess,
    GitHubRepositoryAccess,
    RepositoryProviderAccess,
    SourceControlConnectionRepository,
    SourceControlQueries,
)
from hub.application.source_control.connections.connection_access import (
    get_github_authorizing_user,
    get_github_connection_access,
    get_repository_provider_access,
)
from hub.application.source_control.repositories.repository_association import associate_repository
from hub.domain.source_control.repository import ConnectedRepository
from hub.infra.authorization import authorize_protected_operation
from identity.contracts import AuthenticatedPrincipal
from shared.authorization.credentials import RequestCredentials
from shared.infra.action import execute_in_action
from shared.mediator import Command, Query


class ActionGitHubRepositoryAccess(GitHubRepositoryAccess):
    """Read authorized GitHub access snapshots without retaining ACTION repositories."""

    def __init__(self, container: AsyncContainer, credentials: RequestCredentials) -> None:
        self._container = container
        self._credentials = credentials

    async def get_repository_provider_access(
        self, *, project_id: UUID, repository_id: UUID
    ) -> RepositoryProviderAccess:
        async def read(action: AsyncContainer) -> RepositoryProviderAccess:
            queries = await action.get(SourceControlQueries)
            return await get_repository_provider_access(
                queries, project_id=project_id, repository_id=repository_id
            )

        return await execute_in_action(self._container, read)

    async def get_available_repositories_access(
        self, *, project_id: UUID, connector_id: UUID
    ) -> AvailableGitHubRepositoriesAccess:
        async def read(action: AsyncContainer) -> AvailableGitHubRepositoriesAccess:
            connections = await action.get(SourceControlConnectionRepository)
            repositories = await action.get(ConnectedRepositoryRepository)
            connection, installation = await get_github_connection_access(
                connections, project_id=project_id, connector_id=connector_id
            )
            github_user_id, github_user_login = get_github_authorizing_user(connection)
            connected_ids = await repositories.connected_provider_repository_ids(
                project_id=project_id, connector_id=connector_id
            )
            return AvailableGitHubRepositoriesAccess(
                installation=installation,
                github_user_id=github_user_id,
                github_user_login=github_user_login,
                connected_provider_repository_ids=connected_ids,
            )

        return await execute_in_action(self._container, read)

    async def get_github_connection_access(
        self, *, project_id: UUID, connector_id: UUID
    ) -> GitHubConnectionAccess:
        async def read(action: AsyncContainer) -> GitHubConnectionAccess:
            connections = await action.get(SourceControlConnectionRepository)
            connection, installation = await get_github_connection_access(
                connections, project_id=project_id, connector_id=connector_id
            )
            user_id, user_login = get_github_authorizing_user(connection)
            return GitHubConnectionAccess(
                connection=connection,
                installation=installation,
                authorizing_user_id=user_id,
                authorizing_user_login=user_login,
            )

        return await execute_in_action(self._container, read)

    async def associate_repository(
        self,
        candidate: ConnectedRepository,
        *,
        principal: AuthenticatedPrincipal,
        operation: Command[Any] | Query[Any],
        allow_existing: bool,
        conflict_message: str,
    ) -> ConnectedRepository:
        async def persist(action: AsyncContainer) -> ConnectedRepository:
            await authorize_protected_operation(
                action, operation, principal=principal, credentials=self._credentials
            )
            connections = await action.get(SourceControlConnectionRepository)
            repositories = await action.get(ConnectedRepositoryRepository)
            return await associate_repository(
                connections,
                repositories,
                candidate,
                allow_existing=allow_existing,
                conflict_message=conflict_message,
            )

        return await execute_in_action(self._container, persist)
