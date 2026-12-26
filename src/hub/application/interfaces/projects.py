"""Project persistence contracts grouped by project use cases."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from uuid import UUID

from hub.domain.projects.membership import ProjectMembership, ProjectMembershipState, ProjectRole
from hub.domain.projects.project import Project


@dataclass(frozen=True, slots=True)
class ProjectMembershipAdminFact:
    project_id: UUID
    member_role: ProjectRole | None
    active_admin_count: int


class ProjectRepository(ABC):
    @abstractmethod
    async def lock_registration(self, organization_id: UUID, project_name: str) -> None: ...

    @abstractmethod
    async def get(self, project_id: UUID) -> Project | None: ...

    @abstractmethod
    async def get_for_update(self, project_id: UUID) -> Project | None: ...

    @abstractmethod
    async def get_by_name(self, organization_id: UUID, project_name: str) -> Project | None: ...

    @abstractmethod
    async def count_for_organization(self, organization_id: UUID) -> int: ...

    @abstractmethod
    async def lock_environment_definition(
        self, *, project_id: UUID, environment_id: UUID
    ) -> None: ...

    @abstractmethod
    async def add(self, project: Project) -> None: ...

    @abstractmethod
    async def save(self, project: Project) -> bool: ...


class ProjectMembershipRepository(ABC):
    @abstractmethod
    async def account_deactivation_facts(
        self, user_id: UUID
    ) -> tuple[ProjectMembershipAdminFact, ...] | None: ...

    @abstractmethod
    async def admin_memberships_for_user(self, user_id: UUID) -> tuple[ProjectMembership, ...]: ...

    @abstractmethod
    async def membership_state(
        self, *, user_id: UUID, project_id: UUID
    ) -> ProjectMembershipState: ...

    @abstractmethod
    async def save_membership(self, membership: ProjectMembership) -> None: ...

    @abstractmethod
    async def remove_membership(self, *, project_id: UUID, user_id: UUID) -> None: ...
