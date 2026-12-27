"""Grant project members scoped access to a connected repository."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.projects import ProjectMembershipRepository
from hub.application.interfaces.source_control import ConnectedRepositoryRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.source_control.repository_access import RepositoryRole
from shared.mediator import AuthorizationMetadata, Command, command_handler


class GrantRepositoryAccessResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    repository_id: UUID
    user_id: UUID
    role: str


class GrantRepositoryAccessCommand(BaseModel, Command[GrantRepositoryAccessResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repository_access.grant", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    user_id: UUID
    role: str


@command_handler(GrantRepositoryAccessCommand)
class GrantRepositoryAccessHandler:
    def __init__(
        self,
        repository: ConnectedRepositoryRepository,
        memberships: ProjectMembershipRepository,
    ) -> None:
        self.repository = repository
        self.memberships = memberships

    async def execute(self, command: GrantRepositoryAccessCommand) -> GrantRepositoryAccessResult:
        role = RepositoryRole.parse(command.role)
        membership_state = await self.memberships.membership_state(
            project_id=command.project_id,
            user_id=command.user_id,
        )
        membership = membership_state.membership
        if not membership_state.active_user or membership is None:
            raise HubApplicationError(
                "project_member_required",
                "ConnectedRepository access can only be granted to a project member",
                kind="conflict",
            )
        repository = await self.repository.get_repository_state(
            project_id=command.project_id, repository_id=command.repository_id
        )
        if repository is None:
            raise HubApplicationError(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        try:
            access = repository.grant_access(membership=membership, role=role)
        except DomainError as error:
            raise HubApplicationError(
                "repository_access_rejected", error.message, kind="conflict"
            ) from error
        await self.repository.grant_repository_access(access)
        return GrantRepositoryAccessResult(
            repository_id=access.repository_id,
            user_id=access.user_id,
            role=access.role.value,
        )
