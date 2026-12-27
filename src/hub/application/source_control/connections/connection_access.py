"""Resolve validated GitHub connection and account access for application use cases."""

from uuid import UUID

from hub.application.interfaces.source_control import (
    GitHubInstallation,
    RepositoryProviderAccess,
    SourceControlConnectionRepository,
    SourceControlQueries,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.source_control.connection import SourceControlConnection


async def get_repository_provider_access(
    queries: SourceControlQueries, *, project_id: UUID, repository_id: UUID
) -> RepositoryProviderAccess:
    context = await queries.get_repository_provider_context(
        project_id=project_id, repository_id=repository_id
    )
    if context is None:
        raise HubApplicationError(
            "repository_not_found", "Connected repository was not found", kind="not_found"
        )
    if not context.repository_connected:
        raise HubApplicationError(
            "repository_disconnected",
            "The connected repository is disconnected",
            kind="unavailable",
        )
    if context.connector_connected is None:
        raise HubApplicationError(
            "connector_not_found", "GitHub connector was not found", kind="not_found"
        )
    if not context.connector_connected:
        raise HubApplicationError(
            "connector_disconnected", "The GitHub connector is disconnected", kind="unavailable"
        )
    if context.installation_id is None:
        raise HubApplicationError(
            "connector_credential_unavailable",
            "The GitHub connector credential is unavailable",
            kind="unavailable",
        )
    return RepositoryProviderAccess(
        context.repository_slug, GitHubInstallation(context.installation_id)
    )


async def get_github_connection_access(
    connections: SourceControlConnectionRepository, *, project_id: UUID, connector_id: UUID
) -> tuple[SourceControlConnection, GitHubInstallation]:
    connection = await connections.get_source_control_connection(
        project_id=project_id, connector_id=connector_id
    )
    if connection is None:
        raise HubApplicationError(
            "connector_not_found", "GitHub connector was not found", kind="not_found"
        )
    if not connection.connected:
        raise HubApplicationError(
            "connector_disconnected", "The GitHub connector is disconnected", kind="unavailable"
        )
    if connection.installation_id is None:
        raise HubApplicationError(
            "connector_credential_unavailable",
            "The GitHub connector credential is unavailable",
            kind="unavailable",
        )
    return connection, GitHubInstallation(connection.installation_id)


def get_github_authorizing_user(connection: SourceControlConnection) -> tuple[int, str]:
    if connection.github_user_id is None or connection.github_user_login is None:
        raise HubApplicationError(
            "connector_user_identity_unavailable",
            "Reconnect GitHub to verify the authorizing user's repository access",
            kind="unavailable",
        )
    return connection.github_user_id, connection.github_user_login
