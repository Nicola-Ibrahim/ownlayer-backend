"""Remove project and organization ownership before Identity deactivates an account."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.interfaces.projects import ProjectMembershipRepository
from hub.domain.errors import DomainError, MembershipPolicyViolation
from hub.domain.organizations.organization import OrganizationRole, may_remove_membership
from hub.domain.projects.membership import ProjectMembershipPolicy, ProjectRole


class DeactivateAccountMembershipsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    allowed: bool


class DeactivateAccountMembershipsCommand(BaseModel, Command[DeactivateAccountMembershipsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.accounts.memberships.deactivate", resource="account", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID


@command_handler(DeactivateAccountMembershipsCommand)
class DeactivateAccountMembershipsHandler:
    def __init__(
        self,
        memberships: ProjectMembershipRepository,
        organizations: OrganizationRepository,
    ) -> None:
        self._memberships = memberships
        self._organizations = organizations

    async def execute(
        self, command: DeactivateAccountMembershipsCommand
    ) -> DeactivateAccountMembershipsResult:
        project_facts = await self._memberships.account_deactivation_facts(command.user_id)
        if project_facts is None:
            return DeactivateAccountMembershipsResult(allowed=False)
        for fact in project_facts:
            try:
                ProjectMembershipPolicy(fact.active_admin_count).require_user_deactivation(
                    removing_admin=fact.member_role is ProjectRole.ADMIN
                )
            except MembershipPolicyViolation:
                return DeactivateAccountMembershipsResult(allowed=False)

        for organization_fact in await self._organizations.owner_membership_facts(command.user_id):
            try:
                if organization_fact.member_role is None or not may_remove_membership(
                    role=OrganizationRole(organization_fact.member_role),
                    active_owner_count=organization_fact.active_owner_count,
                ):
                    return DeactivateAccountMembershipsResult(allowed=False)
            except DomainError:
                return DeactivateAccountMembershipsResult(allowed=False)

        for membership in await self._memberships.admin_memberships_for_user(command.user_id):
            await self._memberships.save_membership(membership.change_role(ProjectRole.DEVELOPER))
        await self._organizations.demote_owner_memberships(command.user_id)
        return DeactivateAccountMembershipsResult(allowed=True)
