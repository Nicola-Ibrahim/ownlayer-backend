from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.projects import ProjectMembershipRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import MembershipPolicyViolation
from hub.domain.projects.membership import ProjectMembership, ProjectMembershipPolicy, ProjectRole


class ProjectAdminBootstrapped(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    user_id: UUID
    role: str


class BootstrapProjectAdminCommand(BaseModel, Command[ProjectAdminBootstrapped]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.admin.bootstrap", resource="project", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    project_id: UUID
    now: datetime


@command_handler(BootstrapProjectAdminCommand)
class BootstrapProjectAdminHandler:
    def __init__(self, repository: ProjectMembershipRepository) -> None:
        self.repository = repository

    async def execute(self, command: BootstrapProjectAdminCommand) -> ProjectAdminBootstrapped:
        state = await self.repository.membership_state(
            user_id=command.user_id, project_id=command.project_id
        )
        if (
            state.active_user
            and state.membership is not None
            and state.membership.role is ProjectRole.ADMIN
        ):
            return ProjectAdminBootstrapped(
                project_id=command.project_id,
                user_id=command.user_id,
                role=state.membership.role.value,
            )
        try:
            ProjectMembershipPolicy(state.active_admin_count).require_first_admin(
                active_user=state.active_user
            )
        except MembershipPolicyViolation as error:
            raise HubApplicationError(
                "project_admin_bootstrap_rejected", error.message, kind="conflict"
            ) from error
        membership = ProjectMembership(command.user_id, command.project_id, ProjectRole("admin"))
        await self.repository.save_membership(membership)
        return ProjectAdminBootstrapped(
            project_id=membership.project_id,
            user_id=membership.user_id,
            role=membership.role.value,
        )
