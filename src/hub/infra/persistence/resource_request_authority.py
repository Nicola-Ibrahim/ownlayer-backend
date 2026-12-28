"""Resolve current project roles under locks held by the calling operation."""

from typing import Literal, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hub.infra.persistence.organizations.models import OrganizationMembershipRow, OrganizationRow
from hub.infra.persistence.projects.models import (
    ProjectMembershipRow,
    ProjectRow,
)
from identity.contracts import IdentityUserDirectory

type ProjectRole = Literal["developer", "admin"]


async def project_roles_for_operation(
    session: AsyncSession,
    identity_users: IdentityUserDirectory,
    user_id: UUID,
    project_ids: tuple[UUID, ...],
    *,
    membership_target_id: UUID | None = None,
) -> dict[UUID, ProjectRole]:
    if not project_ids:
        return {}
    # Acquire every project lock before the account and membership rows. Membership
    # changes take the stronger project lock up front to avoid an upgrade deadlock.
    projects = (
        await session.scalars(
            select(ProjectRow.id)
            .where(ProjectRow.id.in_(project_ids))
            .order_by(ProjectRow.id)
            .with_for_update(read=membership_target_id is None)
        )
    ).all()
    if not projects:
        return {}
    # Project locks serialize membership-sensitive account deactivation. Avoid
    # locking the Identity account row here: session revalidation later in the
    # same ACTION may need its stronger lock, and upgrading a shared lock while
    # another transaction updates credentials can deadlock.
    active_user_ids = await identity_users.active_user_ids((user_id,))
    if user_id not in active_user_ids:
        return {}
    rows = await session.execute(
        select(ProjectMembershipRow.project_id, ProjectMembershipRow.role)
        .join(ProjectRow, ProjectRow.id == ProjectMembershipRow.project_id)
        .join(
            OrganizationMembershipRow,
            (OrganizationMembershipRow.organization_id == ProjectRow.organization_id)
            & (OrganizationMembershipRow.user_id == ProjectMembershipRow.user_id),
        )
        .where(
            ProjectMembershipRow.user_id == user_id,
            ProjectMembershipRow.project_id.in_(projects),
            OrganizationMembershipRow.active.is_(True),
            OrganizationMembershipRow.organization_id.in_(
                select(OrganizationRow.id).where(OrganizationRow.active.is_(True))
            ),
        )
        .order_by(ProjectMembershipRow.project_id)
        .with_for_update(read=True)
    )
    return {
        project_id: cast(ProjectRole, role)
        for project_id, role in rows
        if role in {"developer", "admin"}
    }
