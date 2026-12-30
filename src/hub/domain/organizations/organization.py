"""Organization ownership and membership domain rules."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError


class OrganizationRole(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"


@dataclass(frozen=True, slots=True)
class Organization:
    id: UUID
    name: str
    created_at: datetime
    active: bool = True
    max_projects: int | None = None
    max_members: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID):
            raise DomainError("Organization identity is invalid.")
        if not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 120:
            raise DomainError("Organization name is invalid.")
        if not isinstance(self.created_at, datetime) or not isinstance(self.active, bool):
            raise DomainError("Organization state is invalid.")
        for value in (self.max_projects, self.max_members):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 1
            ):
                raise DomainError("Organization admission limits must be positive integers.")

    def set_admission_limits(
        self, *, max_projects: int | None, max_members: int | None
    ) -> Organization:
        """Set optional tenant admission caps; existing data remains accessible."""
        return Organization(
            id=self.id,
            name=self.name,
            created_at=self.created_at,
            active=self.active,
            max_projects=max_projects,
            max_members=max_members,
        )

    def require_project_slot(self, *, current_projects: int) -> None:
        if not self.active:
            raise DomainError("Inactive organizations cannot create projects.")
        if (
            isinstance(current_projects, bool)
            or not isinstance(current_projects, int)
            or current_projects < 0
        ):
            raise DomainError("Organization project admission facts are invalid.")
        if self.max_projects is not None and current_projects >= self.max_projects:
            raise DomainError("Organization project limit has been reached.")

    def require_member_slot(self, *, reserved_members: int) -> None:
        if not self.active:
            raise DomainError("Inactive organizations cannot add members.")
        if (
            isinstance(reserved_members, bool)
            or not isinstance(reserved_members, int)
            or reserved_members < 0
        ):
            raise DomainError("Organization member admission facts are invalid.")
        if self.max_members is not None and reserved_members >= self.max_members:
            raise DomainError("Organization member limit has been reached.")

    def transfer_ownership(
        self,
        *,
        current_owner: OrganizationMembership,
        successor: OrganizationMembership,
    ) -> tuple[OrganizationMembership, OrganizationMembership]:
        if not isinstance(current_owner, OrganizationMembership) or not isinstance(
            successor, OrganizationMembership
        ):
            raise DomainError("Organization ownership transfer is invalid.")
        if not self.active:
            raise DomainError("Inactive organizations cannot transfer ownership.")
        if (
            current_owner.organization_id != self.id
            or successor.organization_id != self.id
            or not current_owner.active
            or not successor.active
            or current_owner.role is not OrganizationRole.OWNER
            or successor.role is OrganizationRole.OWNER
            or current_owner.user_id == successor.user_id
        ):
            raise DomainError("Organization ownership transfer is invalid.")
        return (
            OrganizationMembership(
                self.id,
                current_owner.user_id,
                OrganizationRole.ADMIN,
                current_owner.joined_at,
            ),
            OrganizationMembership(
                self.id,
                successor.user_id,
                OrganizationRole.OWNER,
                successor.joined_at,
            ),
        )


@dataclass(frozen=True, slots=True)
class OrganizationMembership:
    organization_id: UUID
    user_id: UUID
    role: OrganizationRole
    joined_at: datetime
    active: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.organization_id, UUID) or not isinstance(self.user_id, UUID):
            raise DomainError("Organization membership identity is invalid.")
        if not isinstance(self.role, OrganizationRole):
            raise DomainError("Organization membership role is invalid.")
        if not isinstance(self.joined_at, datetime) or not isinstance(self.active, bool):
            raise DomainError("Organization membership state is invalid.")


def may_remove_membership(*, role: OrganizationRole, active_owner_count: int) -> bool:
    """Keep every active organization under at least one active owner."""
    if active_owner_count < 1:
        raise DomainError("An organization must have an active owner.")
    return role is not OrganizationRole.OWNER or active_owner_count > 1


@dataclass(frozen=True, slots=True)
class OrganizationInvitation:
    id: UUID
    organization_id: UUID
    user_id: UUID
    role: OrganizationRole
    invited_by: UUID
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None = None

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (self.id, self.organization_id, self.user_id, self.invited_by)
        ):
            raise DomainError("Organization invitation identity is invalid.")
        if self.role not in {OrganizationRole.ADMIN, OrganizationRole.MEMBER}:
            raise DomainError("Organization invitations cannot grant ownership.")
        if self.expires_at <= self.created_at:
            raise DomainError("Organization invitation expiry is invalid.")

    def accept(
        self,
        *,
        actor_id: UUID,
        now: datetime,
        current_membership: OrganizationMembership | None = None,
    ) -> tuple[OrganizationInvitation, OrganizationMembership]:
        if actor_id != self.user_id:
            raise DomainError("Only the invited account can accept this invitation.")
        if self.accepted_at is not None or now >= self.expires_at:
            raise DomainError("Organization invitation is no longer active.")
        if current_membership is not None:
            if (
                current_membership.organization_id != self.organization_id
                or current_membership.user_id != self.user_id
            ):
                raise DomainError("Organization membership does not match the invitation.")
            if current_membership.active:
                raise DomainError("The invited account is already an organization member.")
        return (
            OrganizationInvitation(
                self.id,
                self.organization_id,
                self.user_id,
                self.role,
                self.invited_by,
                self.created_at,
                self.expires_at,
                now,
            ),
            OrganizationMembership(self.organization_id, self.user_id, self.role, now),
        )
