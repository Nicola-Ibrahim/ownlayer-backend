from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.source_control import ConnectedRepositoryStore
from hub.application.shared.errors import HubApplicationError


class RepositoryDisconnected(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    repository_id: UUID


class DisconnectRepositoryCommand(BaseModel, Command[RepositoryDisconnected]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repositories.disconnect", resource="repository"
    )

    project_id: UUID
    repository_id: UUID


@command_handler(DisconnectRepositoryCommand)
class DisconnectRepositoryHandler:
    def __init__(self, repository: ConnectedRepositoryStore) -> None:
        self.repository = repository

    async def execute(self, command: DisconnectRepositoryCommand) -> RepositoryDisconnected:
        repository = await self.repository.get_repository_state(
            project_id=command.project_id, repository_id=command.repository_id
        )
        if repository is None:
            raise HubApplicationError(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        disconnected = repository.disconnect()
        if not await self.repository.save_repository(disconnected):
            raise HubApplicationError(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        await self.repository.revoke_all_repository_access(
            project_id=disconnected.project_id, repository_id=disconnected.id
        )
        return RepositoryDisconnected(
            project_id=disconnected.project_id, repository_id=disconnected.id
        )
