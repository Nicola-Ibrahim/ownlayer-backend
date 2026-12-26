from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import (
    GitHubInstallation,
    SourceControlConnectionRepository,
    SourceControlQueries,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.source_control.connection import SourceControlConnection
from shared.mediator import AuthorizationMetadata, Query, query_handler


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


class SourceControlConnectionDetails(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    provider: str
    account: str
    connected_by: UUID
    connected_at: datetime
    connected: bool


class ListSourceControlConnectionsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[SourceControlConnectionDetails, ...]
    has_more: bool


class ListSourceControlConnectionsQuery(BaseModel, Query[ListSourceControlConnectionsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.connections.list", resource="repository"
    )

    project_id: UUID
    after: tuple[datetime, UUID] | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListSourceControlConnectionsQuery)
class ListSourceControlConnectionsHandler:
    def __init__(self, repository: SourceControlQueries) -> None:
        self.repository = repository

    async def execute(
        self, query: ListSourceControlConnectionsQuery
    ) -> ListSourceControlConnectionsResult:
        return await self.repository.list_source_control_connections(
            project_id=query.project_id,
            after=query.after,
            limit=query.limit,
        )
