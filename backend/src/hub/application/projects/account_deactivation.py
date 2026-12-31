"""Hub membership coordination required before Identity deactivates an account."""

from uuid import UUID

from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.interfaces.projects import ProjectMembershipRepository
from hub.contracts import HubAccountDeactivation
from hub.domain.errors import DomainError, MembershipPolicyViolation
from hub.domain.organizations.organization import OrganizationRole, may_remove_membership
from hub.domain.projects.membership import ProjectMembershipPolicy, ProjectRole


class ProjectAccountDeactivation(HubAccountDeactivation):
    """Apply project administrator invariants and persist related membership updates."""

    def __init__(
        self,
        memberships: ProjectMembershipRepository,
        organizations: OrganizationRepository,
    ) -> None:
        self._memberships = memberships
        self._organizations = organizations

    async def allow_user_deactivation(self, user_id: UUID) -> bool:
        facts = await self._memberships.account_deactivation_facts(user_id)
        if facts is None:
            return False
        for fact in facts:
            try:
                ProjectMembershipPolicy(fact.active_admin_count).require_user_deactivation(
                    removing_admin=fact.member_role is ProjectRole.ADMIN
                )
            except MembershipPolicyViolation:
                return False
        for organization_fact in await self._organizations.owner_membership_facts(user_id):
            try:
                if organization_fact.member_role is None:
                    return False
                if not may_remove_membership(
                    role=OrganizationRole(organization_fact.member_role),
                    active_owner_count=organization_fact.active_owner_count,
                ):
                    return False
            except DomainError:
                return False
        return True

    async def demote_user_admin_memberships(self, user_id: UUID) -> None:
        memberships = await self._memberships.admin_memberships_for_user(user_id)
        for membership in memberships:
            await self._memberships.save_membership(membership.change_role(ProjectRole.DEVELOPER))
        await self._organizations.demote_owner_memberships(user_id)
