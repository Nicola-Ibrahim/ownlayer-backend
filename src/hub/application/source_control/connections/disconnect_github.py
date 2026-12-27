from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from shared.mediator import AuthorizationMetadata, Command, command_handler


class GitHubDisconnected(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    connector_id: UUID


class DisconnectGitHubCommand(BaseModel, Command[GitHubDisconnected]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.connection.disconnect", resource="repository"
    )

    project_id: UUID
    connector_id: UUID


@command_handler(DisconnectGitHubCommand)
class DisconnectGitHubHandler:
    def __init__(
        self,
        connections: SourceControlConnectionRepository,
        repositories: ConnectedRepositoryRepository,
    ) -> None:
        self.connections = connections
        self.repositories = repositories

    async def execute(self, command: DisconnectGitHubCommand) -> GitHubDisconnected:
        integration = await self.connections.get_source_control_connection(
            project_id=command.project_id, connector_id=command.connector_id, for_update=True
        )
        if integration is None:
            raise HubApplicationError(
                "connector_not_found", "GitHub connector was not found", kind="not_found"
            )
        repositories = await self.repositories.list_repositories_for_connector(
            project_id=integration.project_id,
            connector_id=integration.id,
            for_update=True,
        )
        for repository in repositories:
            disconnected_repository = repository.disconnect()
            if not await self.repositories.save_repository(disconnected_repository):
                raise HubApplicationError(
                    "repository_not_found",
                    "Connected repository was not found",
                    kind="not_found",
                )
            await self.repositories.revoke_all_repository_access(
                project_id=disconnected_repository.project_id,
                repository_id=disconnected_repository.id,
            )
        disconnected = integration.disconnect()
        if integration.connected and not await self.connections.disconnect_source_control(
            disconnected
        ):
            raise HubApplicationError(
                "connector_not_found", "GitHub connector was not found", kind="not_found"
            )
        return GitHubDisconnected(project_id=disconnected.project_id, connector_id=disconnected.id)
