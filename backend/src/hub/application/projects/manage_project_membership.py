from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.projects import ProjectMembershipRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import MembershipPolicyViolation
from hub.domain.projects.membership import ProjectMembership, ProjectMembershipPolicy, ProjectRole
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class ProjectMembershipChanged(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    user_id: UUID
    role: ProjectRole | None


class ManageProjectMembershipCommand(BaseModel, Command[ProjectMembershipChanged]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.members.manage", resource="project_membership"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    user_id: UUID
    role: str | None


@command_handler(ManageProjectMembershipCommand)
class ManageProjectMembershipHandler:
    def __init__(
        self,
        repository: ProjectMembershipRepository,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self.repository, self.principal = repository, principal

    async def execute(self, command: ManageProjectMembershipCommand) -> ProjectMembershipChanged:
        role = ProjectRole(command.role) if command.role is not None else None
        state = await self.repository.membership_state(
            user_id=command.user_id,
            project_id=command.project_id,
            actor_id=self.principal.user_id,
        )
        if state.actor_is_active_admin is not True:
            raise HubApplicationError(
                "membership_change_forbidden",
                "An active project administrator is required",
                kind="forbidden",
            )
        if not state.active_user:
            raise HubApplicationError(
                "membership_target_not_found",
                "Active user and project are required",
                kind="not_found",
            )
        try:
            ProjectMembershipPolicy(state.active_admin_count).require_membership_change(
                actor_id=self.principal.user_id,
                member_id=command.user_id,
                current_role=state.membership.role if state.membership else None,
                role=role,
            )
            membership = None
            if role is not None:
                membership = ProjectMembership(command.user_id, command.project_id, role)
        except MembershipPolicyViolation as error:
            raise HubApplicationError(
                "membership_change_rejected", error.message, kind="conflict"
            ) from error
        if membership is None:
            await self.repository.remove_membership(
                project_id=command.project_id, user_id=command.user_id
            )
        else:
            await self.repository.save_membership(membership)
        return ProjectMembershipChanged(
            project_id=command.project_id,
            user_id=command.user_id,
            role=role,
        )
