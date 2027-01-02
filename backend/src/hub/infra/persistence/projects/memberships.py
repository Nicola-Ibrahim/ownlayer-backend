"""Project membership persistence and scoped member projections."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.projects import (
    ProjectMembershipAdminFact,
    ProjectMembershipRepository,
)
from hub.application.projects.list_project_members import (
    ListProjectMembersResult,
    ProjectMemberDetails,
)
from hub.domain.projects.membership import (
    ProjectMembership,
    ProjectMembershipState,
    ProjectRole,
)
from hub.infra.persistence.organizations.models import (
    OrganizationMembershipRow,
    OrganizationRow,
)
from hub.infra.persistence.projects.models import (
    ProjectMembershipRow,
    ProjectRow,
)
from identity.application.users.account_facts import (
    GetAccountProfilesQuery,
    GetActiveUserIdsQuery,
    LockUserIdsCommand,
)
from identity.infra.facade import IdentityFacade


class SQLAlchemyProjectMembershipRepository(ProjectMembershipRepository):
    def __init__(self, session: AsyncSession, identity: IdentityFacade) -> None:
        self._session = session
        self._identity = identity

    async def _project_ids_for_member(self, user_id: UUID) -> tuple[UUID, ...]:
        ids = await self._session.scalars(
            select(ProjectMembershipRow.project_id)
            .where(ProjectMembershipRow.user_id == user_id)
            .order_by(ProjectMembershipRow.project_id)
        )
        return tuple(ids.all())

    async def _active_admin_count(self, project_id: UUID) -> int:
        admin_ids = tuple(
            await self._session.scalars(
                select(ProjectMembershipRow.user_id)
                .join(ProjectRow, ProjectRow.id == ProjectMembershipRow.project_id)
                .join(
                    OrganizationMembershipRow,
                    (OrganizationMembershipRow.organization_id == ProjectRow.organization_id)
                    & (OrganizationMembershipRow.user_id == ProjectMembershipRow.user_id),
                )
                .where(
                    ProjectMembershipRow.project_id == project_id,
                    ProjectMembershipRow.role == ProjectRole.ADMIN.value,
                    OrganizationMembershipRow.active.is_(True),
                )
            )
        )
        result = await self._identity.query(GetActiveUserIdsQuery(user_ids=admin_ids))
        if result.is_fail:
            raise result.failure.error
        active_users = frozenset(result.value.user_ids)
        return len(active_users)

    async def _lock_user_project_ids(self, user_id: UUID) -> tuple[UUID, ...] | None:
        """Lock project rows in UUID order after the target account row is locked."""
        initial = await self._project_ids_for_member(user_id)
        if initial:
            locked_projects = await self._session.scalars(
                select(ProjectRow)
                .where(ProjectRow.id.in_(initial))
                .order_by(ProjectRow.id)
                .with_for_update()
            )
            locked_projects.all()
        current = await self._project_ids_for_member(user_id)
        # A concurrent membership outside this lock set requires a fresh action transaction.
        if not set(current).issubset(initial):
            return None
        return current

    async def account_deactivation_facts(
        self, user_id: UUID
    ) -> tuple[ProjectMembershipAdminFact, ...] | None:
        # Identity deactivation locks the account before this call; repeat the
        # same lock here so callers cannot accidentally invert account/project
        # lock ordering.
        result = await self._identity.execute(LockUserIdsCommand(user_ids=(user_id,)))
        if result.is_fail:
            raise result.failure.error
        project_ids = await self._lock_user_project_ids(user_id)
        if project_ids is None:
            return None
        facts: list[ProjectMembershipAdminFact] = []
        for project_id in project_ids:
            role = await self._session.scalar(
                select(ProjectMembershipRow.role).where(
                    ProjectMembershipRow.user_id == user_id,
                    ProjectMembershipRow.project_id == project_id,
                )
            )
            facts.append(
                ProjectMembershipAdminFact(
                    project_id=project_id,
                    member_role=ProjectRole(role) if role is not None else None,
                    active_admin_count=await self._active_admin_count(project_id),
                )
            )
        return tuple(facts)

    async def admin_memberships_for_user(self, user_id: UUID) -> tuple[ProjectMembership, ...]:
        rows = await self._session.scalars(
            select(ProjectMembershipRow)
            .where(
                ProjectMembershipRow.user_id == user_id,
                ProjectMembershipRow.role == ProjectRole.ADMIN.value,
            )
            .order_by(ProjectMembershipRow.project_id)
        )
        return tuple(
            ProjectMembership(row.user_id, row.project_id, ProjectRole(row.role)) for row in rows
        )

    async def membership_state(
        self, *, user_id: UUID, project_id: UUID, actor_id: UUID | None = None
    ) -> ProjectMembershipState:
        locked_user_ids = tuple(sorted({user_id, actor_id} if actor_id is not None else {user_id}))
        locked = await self._identity.execute(LockUserIdsCommand(user_ids=locked_user_ids))
        if locked.is_fail:
            raise locked.failure.error
        if not await self.lock_project_membership_admin_scope(project_id):
            return ProjectMembershipState(False, None, 0)
        active = await self._identity.query(GetActiveUserIdsQuery(user_ids=locked_user_ids))
        if active.is_fail:
            raise active.failure.error
        active_users = frozenset(active.value.user_ids)
        row = await self._session.get(
            ProjectMembershipRow, (user_id, project_id), with_for_update=True
        )
        membership = (
            ProjectMembership(user_id, project_id, ProjectRole(row.role))
            if row is not None
            else None
        )
        actor_is_active_admin = None
        if actor_id is not None:
            actor_role = await self._session.scalar(
                select(ProjectMembershipRow.role)
                .join(ProjectRow, ProjectRow.id == ProjectMembershipRow.project_id)
                .join(
                    OrganizationMembershipRow,
                    (OrganizationMembershipRow.organization_id == ProjectRow.organization_id)
                    & (OrganizationMembershipRow.user_id == ProjectMembershipRow.user_id),
                )
                .where(
                    ProjectMembershipRow.user_id == actor_id,
                    ProjectMembershipRow.project_id == project_id,
                    OrganizationMembershipRow.active.is_(True),
                )
            )
            actor_is_active_admin = (
                actor_id in active_users and actor_role == ProjectRole.ADMIN.value
            )
        return ProjectMembershipState(
            active_user=user_id in active_users,
            membership=membership,
            active_admin_count=await self._active_admin_count(project_id),
            actor_is_active_admin=actor_is_active_admin,
        )

    async def save_membership(self, membership: ProjectMembership) -> None:
        locked = await self._identity.execute(LockUserIdsCommand(user_ids=(membership.user_id,)))
        if locked.is_fail:
            raise locked.failure.error
        await self.lock_project_membership_admin_scope(membership.project_id)
        row = await self._session.get(
            ProjectMembershipRow,
            (membership.user_id, membership.project_id),
            with_for_update=True,
        )
        if row is None:
            organization_id = await self._session.scalar(
                select(ProjectRow.organization_id).where(ProjectRow.id == membership.project_id)
            )
            if organization_id is None:
                return
            self._session.add(
                ProjectMembershipRow(
                    user_id=membership.user_id,
                    project_id=membership.project_id,
                    organization_id=organization_id,
                    role=membership.role.value,
                )
            )
        else:
            row.role = membership.role.value

    async def remove_membership(self, *, project_id: UUID, user_id: UUID) -> None:
        locked = await self._identity.execute(LockUserIdsCommand(user_ids=(user_id,)))
        if locked.is_fail:
            raise locked.failure.error
        if not await self.lock_project_membership_admin_scope(project_id):
            return
        row = await self._session.get(
            ProjectMembershipRow, (user_id, project_id), with_for_update=True
        )
        if row is not None:
            await self._session.delete(row)

    async def lock_project_membership_admin_scope(self, project_id: UUID) -> bool:
        project = await self._session.scalar(
            select(ProjectRow).where(ProjectRow.id == project_id).with_for_update()
        )
        return project is not None

    async def list_project_members(
        self, *, project_id: UUID, after: UUID | None, limit: int
    ) -> ListProjectMembersResult:
        statement = (
            select(ProjectMembershipRow.user_id, ProjectMembershipRow.role)
            .join(ProjectRow, ProjectRow.id == ProjectMembershipRow.project_id)
            .join(
                OrganizationMembershipRow,
                (OrganizationMembershipRow.organization_id == ProjectRow.organization_id)
                & (OrganizationMembershipRow.user_id == ProjectMembershipRow.user_id),
            )
            .where(
                ProjectMembershipRow.project_id == project_id,
                OrganizationMembershipRow.active.is_(True),
                OrganizationMembershipRow.organization_id.in_(
                    select(OrganizationRow.id).where(OrganizationRow.active.is_(True))
                ),
            )
        )
        if after is not None:
            statement = statement.where(ProjectMembershipRow.user_id > after)
        memberships = tuple(
            (
                await self._session.execute(
                    statement.order_by(ProjectMembershipRow.user_id).limit(limit + 1)
                )
            ).all()
        )
        has_more = len(memberships) > limit
        membership_page = memberships[:limit]
        profile_result = await self._identity.query(
            GetAccountProfilesQuery(user_ids=tuple(user_id for user_id, _ in membership_page))
        )
        if profile_result.is_fail:
            raise profile_result.failure.error
        profiles = profile_result.value.profiles
        roles: dict[UUID, str] = {user_id: role for user_id, role in membership_page}
        return ListProjectMembersResult(
            items=tuple(
                ProjectMemberDetails(
                    user_id=profile.user_id,
                    username=profile.username,
                    role=roles[profile.user_id],
                    is_active=profile.active,
                )
                for profile in sorted(profiles, key=lambda item: item.user_id)
            ),
            has_more=has_more,
        )
