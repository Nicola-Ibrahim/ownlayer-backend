"""Revoke a member's scoped access to a connected repository."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.source_control import ConnectedRepositoryRepository
from shared.mediator import AuthorizationMetadata, Command, command_handler


class RepositoryAccessRevoked(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    repository_id: UUID
    user_id: UUID


class RevokeRepositoryAccessCommand(BaseModel, Command[RepositoryAccessRevoked]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repository_access.revoke", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    user_id: UUID


@command_handler(RevokeRepositoryAccessCommand)
class RevokeRepositoryAccessHandler:
    def __init__(self, repository: ConnectedRepositoryRepository) -> None:
        self.repository = repository

    async def execute(self, command: RevokeRepositoryAccessCommand) -> RepositoryAccessRevoked:
        await self.repository.revoke_repository_access(
            project_id=command.project_id,
            repository_id=command.repository_id,
            user_id=command.user_id,
        )
        return RepositoryAccessRevoked(
            project_id=command.project_id,
            repository_id=command.repository_id,
            user_id=command.user_id,
        )
