"""Invite a user to an organization."""

from datetime import UTC, datetime, timedelta
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.organizations.organization import OrganizationInvitation, OrganizationRole
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.users.account_facts import GetActiveUserIdsQuery
from identity.infra.facade import IdentityFacade


class OrganizationInvitationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    invitation_id: UUID
    organization_id: UUID
    role: str
    expires_at: datetime


class InviteOrganizationMemberCommand(BaseModel, Command[OrganizationInvitationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.members.invite", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    organization_id: UUID
    user_id: UUID
    role: str = "member"


@command_handler(InviteOrganizationMemberCommand)
class InviteOrganizationMemberHandler:
    def __init__(
        self,
        organizations: OrganizationRepository,
        identity: IdentityFacade,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._organizations = organizations
        self._identity = identity
        self._principal = principal

    async def execute(
        self, command: InviteOrganizationMemberCommand
    ) -> OrganizationInvitationResult:
        try:
            role = OrganizationRole(command.role)
        except ValueError as error:
            raise HubApplicationError(
                "invalid_role", "Invalid organization role", kind="invalid"
            ) from error
        if role not in {OrganizationRole.ADMIN, OrganizationRole.MEMBER}:
            raise HubApplicationError(
                "invalid_role", "Owners cannot be assigned by invitation", kind="invalid"
            )
        active = await self._identity.query(GetActiveUserIdsQuery(user_ids=(command.user_id,)))
        if active.is_fail:
            raise active.failure.error
        if command.user_id not in active.value.user_ids:
            raise HubApplicationError("user_not_found", "Active user not found", kind="not_found")
        organization = await self._organizations.get_for_update(command.organization_id)
        if organization is None or not organization.active:
            raise HubApplicationError(
                "organization_not_found", "Organization not found", kind="not_found"
            )
        now = datetime.now(UTC)
        try:
            organization.require_member_slot(
                reserved_members=await self._organizations.reserved_member_count(
                    organization.id, now=now, excluding_user_id=command.user_id
                )
            )
        except DomainError as error:
            raise HubApplicationError(
                "organization_member_limit",
                "The organization cannot reserve another member seat",
                kind="conflict",
            ) from error
        current_membership = await self._organizations.get_membership_for_update(
            command.organization_id, command.user_id
        )
        if current_membership is not None and current_membership.active:
            raise HubApplicationError(
                "already_member", "User is already an organization member", kind="conflict"
            )
        invitation = OrganizationInvitation(
            id=uuid4(),
            organization_id=command.organization_id,
            user_id=command.user_id,
            role=role,
            invited_by=self._principal.user_id,
            created_at=now,
            expires_at=now + timedelta(days=7),
        )
        await self._organizations.invite(invitation)
        return OrganizationInvitationResult(
            invitation_id=invitation.id,
            organization_id=invitation.organization_id,
            role=invitation.role.value,
            expires_at=invitation.expires_at,
        )
