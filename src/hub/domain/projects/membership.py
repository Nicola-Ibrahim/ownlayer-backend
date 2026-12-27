"""Membership relationships, project roles, and administrator invariants."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError, InvalidProjectRole, MembershipPolicyViolation


class ProjectRole(StrEnum):
    DEVELOPER = "developer"
    ADMIN = "admin"

    @classmethod
    def _missing_(cls, value: object) -> "ProjectRole":
        raise InvalidProjectRole()


@dataclass(frozen=True, slots=True)
class ProjectMembership:
    user_id: UUID
    project_id: UUID
    role: ProjectRole

    def __post_init__(self) -> None:
        if not isinstance(self.user_id, UUID) or not isinstance(self.project_id, UUID):
            raise DomainError("Project membership identities must be UUIDs.")
        if not isinstance(self.role, ProjectRole):
            raise InvalidProjectRole()

    def change_role(self, role: ProjectRole) -> "ProjectMembership":
        if not isinstance(role, ProjectRole):
            raise InvalidProjectRole()
        if role is self.role:
            return self
        return ProjectMembership(self.user_id, self.project_id, role)


@dataclass(frozen=True, slots=True)
class ProjectMembershipState:
    active_user: bool
    membership: ProjectMembership | None
    active_admin_count: int
    actor_is_active_admin: bool | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.active_user, bool)
            or (self.membership is not None and not isinstance(self.membership, ProjectMembership))
            or isinstance(self.active_admin_count, bool)
            or not isinstance(self.active_admin_count, int)
            or self.active_admin_count < 0
            or (
                self.actor_is_active_admin is not None
                and not isinstance(self.actor_is_active_admin, bool)
            )
        ):
            raise DomainError("Active administrator count must be a non-negative integer.")


@dataclass(frozen=True, slots=True)
class ProjectMembershipPolicy:
    active_admin_count: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.active_admin_count, bool)
            or not isinstance(self.active_admin_count, int)
            or self.active_admin_count < 0
        ):
            raise DomainError("Active administrator count must be a non-negative integer.")

    def may_remove_active_admin(self, *, removing_admin: bool) -> bool:
        return not removing_admin or self.active_admin_count > 1

    def require_user_deactivation(self, *, removing_admin: bool) -> None:
        if not self.may_remove_active_admin(removing_admin=removing_admin):
            raise MembershipPolicyViolation(
                "A project must retain at least one active administrator"
            )

    def require_first_admin(self, *, active_user: bool) -> None:
        if not active_user:
            raise MembershipPolicyViolation(
                "An active user is required to bootstrap project administration."
            )
        if self.active_admin_count:
            raise MembershipPolicyViolation("Project already has an administrator.")

    def require_membership_change(
        self,
        *,
        actor_id: UUID,
        member_id: UUID,
        current_role: ProjectRole | None,
        role: ProjectRole | None,
    ) -> None:
        if not isinstance(actor_id, UUID) or not isinstance(member_id, UUID):
            raise DomainError("Project membership actor and member identities must be UUIDs.")
        if (current_role is not None and not isinstance(current_role, ProjectRole)) or (
            role is not None and not isinstance(role, ProjectRole)
        ):
            raise InvalidProjectRole()
        if actor_id == member_id:
            raise MembershipPolicyViolation("Ask another project administrator to change your role")
        current_is_admin = current_role is ProjectRole.ADMIN
        requested_is_admin = role is ProjectRole.ADMIN
        resulting_admin_count = self.active_admin_count
        if current_is_admin and not requested_is_admin:
            resulting_admin_count -= 1
        elif requested_is_admin and not current_is_admin:
            resulting_admin_count += 1
        if resulting_admin_count < 1:
            raise MembershipPolicyViolation("A project must retain at least one administrator")
