"""Issue, list, and accept invitations to existing beta accounts."""

from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.organizations.organization import (
    OrganizationInvitation,
    OrganizationRole,
)
from identity.contracts import AuthenticatedPrincipal, IdentityUserDirectory
from shared.mediator import AuthorizationMetadata, Command, Query, command_handler, query_handler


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
        users: IdentityUserDirectory,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._organizations = organizations
        self._users = users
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
        if command.user_id not in await self._users.active_user_ids((command.user_id,)):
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


class MyOrganizationInvitationsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    items: tuple[OrganizationInvitationResult, ...]
    has_more: bool


class ListMyOrganizationInvitationsQuery(BaseModel, Query[MyOrganizationInvitationsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.invitations.list", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


class OrganizationInvitationReader(ABC):
    @abstractmethod
    async def list_my_invitations(
        self, user_id: UUID, *, after: UUID | None, limit: int
    ) -> MyOrganizationInvitationsResult: ...


@query_handler(ListMyOrganizationInvitationsQuery)
class ListMyOrganizationInvitationsHandler:
    def __init__(
        self, reader: OrganizationInvitationReader, principal: AuthenticatedPrincipal
    ) -> None:
        self._reader = reader
        self._principal = principal

    async def execute(
        self, query: ListMyOrganizationInvitationsQuery
    ) -> MyOrganizationInvitationsResult:
        return await self._reader.list_my_invitations(
            self._principal.user_id, after=query.after, limit=query.limit
        )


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
