"""Organization persistence contracts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from hub.domain.organizations.organization import (
    Organization,
    OrganizationInvitation,
    OrganizationMembership,
)

if TYPE_CHECKING:
    from hub.application.organizations.list_my_organization_invitations import (
        MyOrganizationInvitationsResult,
    )
    from hub.application.organizations.list_organizations import ListOrganizationsResult


@dataclass(frozen=True, slots=True)
class OrganizationOwnerFact:
    organization_id: UUID
    member_role: str | None
    active_owner_count: int


class OrganizationRepository(ABC):
    @abstractmethod
    async def list_organizations(
        self, user_id: UUID, *, after: UUID | None, limit: int
    ) -> ListOrganizationsResult: ...

    @abstractmethod
    async def create(self, organization: Organization, owner: OrganizationMembership) -> None: ...

    @abstractmethod
    async def get_for_update(self, organization_id: UUID) -> Organization | None: ...

    @abstractmethod
    async def reserved_member_count(
        self, organization_id: UUID, *, now: datetime, excluding_user_id: UUID | None = None
    ) -> int: ...

    @abstractmethod
    async def save_admission_limits(self, organization: Organization) -> bool: ...

    @abstractmethod
    async def invite(self, invitation: OrganizationInvitation) -> None: ...

    @abstractmethod
    async def invitations_for_user(self, user_id: UUID) -> tuple[OrganizationInvitation, ...]: ...

    @abstractmethod
    async def list_my_invitations(
        self, user_id: UUID, *, after: UUID | None, limit: int
    ) -> MyOrganizationInvitationsResult: ...

    @abstractmethod
    async def get_invitation_for_update(
        self, invitation_id: UUID
    ) -> OrganizationInvitation | None: ...

    @abstractmethod
    async def invitation_organization_id(self, invitation_id: UUID) -> UUID | None: ...

    @abstractmethod
    async def get_membership_for_update(
        self, organization_id: UUID, user_id: UUID
    ) -> OrganizationMembership | None: ...

    @abstractmethod
    async def list_members(self, organization_id: UUID) -> tuple[OrganizationMembership, ...]: ...

    @abstractmethod
    async def list_member_page(
        self, organization_id: UUID, *, after: UUID | None, limit: int
    ) -> tuple[OrganizationMembership, ...]: ...

    @abstractmethod
    async def save_membership(self, membership: OrganizationMembership) -> bool: ...

    @abstractmethod
    async def accept_invitation(
        self, invitation: OrganizationInvitation, membership: OrganizationMembership
    ) -> None: ...

    @abstractmethod
    async def owner_membership_facts(self, user_id: UUID) -> tuple[OrganizationOwnerFact, ...]: ...

    @abstractmethod
    async def demote_owner_memberships(self, user_id: UUID) -> None: ...
