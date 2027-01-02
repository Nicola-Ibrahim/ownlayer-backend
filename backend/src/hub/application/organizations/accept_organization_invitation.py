"""Accept an organization invitation."""

from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class AcceptOrganizationInvitationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    organization_id: UUID
    user_id: UUID
    role: str


class AcceptOrganizationInvitationCommand(BaseModel, Command[AcceptOrganizationInvitationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.invitations.accept", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    invitation_id: UUID


@command_handler(AcceptOrganizationInvitationCommand)
class AcceptOrganizationInvitationHandler:
    def __init__(
        self, organizations: OrganizationRepository, principal: AuthenticatedPrincipal
    ) -> None:
        self._organizations = organizations
        self._principal = principal

    async def execute(
        self, command: AcceptOrganizationInvitationCommand
    ) -> AcceptOrganizationInvitationResult:
        organization_id = await self._organizations.invitation_organization_id(
            command.invitation_id
        )
        if organization_id is None:
            raise HubApplicationError(
                "invitation_not_found", "Invitation not found", kind="not_found"
            )
        organization = await self._organizations.get_for_update(organization_id)
        if organization is None or not organization.active:
            raise HubApplicationError(
                "invitation_not_found", "Invitation not found", kind="not_found"
            )
        invitation = await self._organizations.get_invitation_for_update(command.invitation_id)
        if invitation is None:
            raise HubApplicationError(
                "invitation_not_found", "Invitation not found", kind="not_found"
            )
        try:
            now = datetime.now(UTC)
            organization.require_member_slot(
                reserved_members=await self._organizations.reserved_member_count(
                    organization.id, now=now, excluding_user_id=self._principal.user_id
                )
            )
        except DomainError as error:
            raise HubApplicationError(
                "organization_member_limit",
                "The organization cannot reserve another member seat",
                kind="conflict",
            ) from error
        try:
            current_membership = await self._organizations.get_membership_for_update(
                invitation.organization_id, invitation.user_id
            )
            accepted, membership = invitation.accept(
                actor_id=self._principal.user_id,
                now=now,
                current_membership=current_membership,
            )
        except DomainError as error:
            raise HubApplicationError(
                "invitation_not_active", error.message, kind="conflict"
            ) from error
        await self._organizations.accept_invitation(accepted, membership)
        return AcceptOrganizationInvitationResult(
            organization_id=membership.organization_id,
            user_id=membership.user_id,
            role=membership.role.value,
        )
