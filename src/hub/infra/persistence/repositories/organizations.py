"""Organization persistence and scoped projections."""

from datetime import datetime
from typing import cast
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.organizations import OrganizationOwnerFact, OrganizationRepository
from hub.application.organizations.invite_organization_member import OrganizationInvitationResult
from hub.application.organizations.list_my_organization_invitations import (
    MyOrganizationInvitationsResult,
    OrganizationInvitationReader,
)
from hub.application.organizations.list_organization_members import OrganizationMembersReader
from hub.application.organizations.list_organizations import (
    ListOrganizationsResult,
    OrganizationListReader,
    OrganizationSummary,
)
from hub.domain.organizations.organization import (
    Organization,
    OrganizationInvitation,
    OrganizationMembership,
    OrganizationRole,
)
from hub.infra.persistence.models.organizations import (
    OrganizationInvitationRow,
    OrganizationMembershipRow,
    OrganizationRow,
)
from identity.contracts import IdentityUserDirectory


class SQLAlchemyOrganizationRepository(
    OrganizationRepository,
    OrganizationListReader,
    OrganizationInvitationReader,
    OrganizationMembersReader,
):
    def __init__(self, session: AsyncSession, identity_users: IdentityUserDirectory) -> None:
        self._session = session
        self._identity_users = identity_users

    async def create(self, organization: Organization, owner: OrganizationMembership) -> None:
        if owner.organization_id != organization.id or owner.role is not OrganizationRole.OWNER:
            raise ValueError("An organization must be created with its owner membership.")
        self._session.add(
            OrganizationRow(
                id=organization.id,
                name=organization.name,
                created_at=organization.created_at,
                active=organization.active,
            )
        )
        self._session.add(
            OrganizationMembershipRow(
                organization_id=owner.organization_id,
                user_id=owner.user_id,
                role=owner.role.value,
                joined_at=owner.joined_at,
                active=owner.active,
            )
        )
        await self._session.flush()

    async def list_organizations(
        self, user_id: UUID, *, after: UUID | None, limit: int
    ) -> ListOrganizationsResult:
        statement = (
            select(OrganizationRow, OrganizationMembershipRow.role)
            .join(
                OrganizationMembershipRow,
                OrganizationMembershipRow.organization_id == OrganizationRow.id,
            )
            .where(
                OrganizationMembershipRow.user_id == user_id,
                OrganizationMembershipRow.active.is_(True),
                OrganizationRow.active.is_(True),
            )
        )
        if after is not None:
            statement = statement.where(OrganizationRow.id > after)
        rows = (
            await self._session.execute(statement.order_by(OrganizationRow.id).limit(limit + 1))
        ).all()
        has_more = len(rows) > limit
        return ListOrganizationsResult(
            items=tuple(
                OrganizationSummary(
                    organization_id=row.id,
                    name=row.name,
                    role=OrganizationRole(role).value,
                    max_projects=row.max_projects,
                    max_members=row.max_members,
                )
                for row, role in rows[:limit]
            ),
            has_more=has_more,
        )

    async def get_for_update(self, organization_id: UUID) -> Organization | None:
        row = await self._session.scalar(
            select(OrganizationRow).where(OrganizationRow.id == organization_id).with_for_update()
        )
        if row is None:
            return None
        return Organization(
            id=row.id,
            name=row.name,
            created_at=row.created_at,
            active=row.active,
            max_projects=row.max_projects,
            max_members=row.max_members,
        )

    async def reserved_member_count(
        self, organization_id: UUID, *, now: datetime, excluding_user_id: UUID | None = None
    ) -> int:
        active_members = select(OrganizationMembershipRow.user_id).where(
            OrganizationMembershipRow.organization_id == organization_id,
            OrganizationMembershipRow.active.is_(True),
        )
        active_count = int(
            await self._session.scalar(select(func.count()).select_from(active_members.subquery()))
            or 0
        )
        pending = select(OrganizationInvitationRow.user_id).where(
            OrganizationInvitationRow.organization_id == organization_id,
            OrganizationInvitationRow.accepted_at.is_(None),
            OrganizationInvitationRow.expires_at > now,
            ~OrganizationInvitationRow.user_id.in_(active_members),
        )
        if excluding_user_id is not None:
            pending = pending.where(OrganizationInvitationRow.user_id != excluding_user_id)
        pending_count = int(
            await self._session.scalar(select(func.count()).select_from(pending.subquery())) or 0
        )
        if excluding_user_id is not None:
            active_count = max(
                0,
                active_count
                - int(
                    await self._session.scalar(
                        select(func.count()).where(
                            OrganizationMembershipRow.organization_id == organization_id,
                            OrganizationMembershipRow.user_id == excluding_user_id,
                            OrganizationMembershipRow.active.is_(True),
                        )
                    )
                    or 0
                ),
            )
        return active_count + pending_count

    async def save_admission_limits(self, organization: Organization) -> bool:
        result = await self._session.execute(
            update(OrganizationRow)
            .where(OrganizationRow.id == organization.id, OrganizationRow.active.is_(True))
            .values(
                max_projects=organization.max_projects,
                max_members=organization.max_members,
            )
            .returning(OrganizationRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def invite(self, invitation: OrganizationInvitation) -> None:
        existing = await self._session.scalar(
            select(OrganizationInvitationRow)
            .where(
                OrganizationInvitationRow.organization_id == invitation.organization_id,
                OrganizationInvitationRow.user_id == invitation.user_id,
            )
            .with_for_update()
        )
        if existing is None:
            existing = OrganizationInvitationRow(
                id=invitation.id,
                organization_id=invitation.organization_id,
                user_id=invitation.user_id,
                role=invitation.role.value,
                invited_by=invitation.invited_by,
                created_at=invitation.created_at,
                expires_at=invitation.expires_at,
            )
            self._session.add(existing)
        else:
            existing.id = invitation.id
            existing.role = invitation.role.value
            existing.invited_by = invitation.invited_by
            existing.created_at = invitation.created_at
            existing.expires_at = invitation.expires_at
            existing.accepted_at = None
        await self._session.flush()

    async def invitations_for_user(self, user_id: UUID) -> tuple[OrganizationInvitation, ...]:
        from datetime import UTC, datetime

        rows = await self._session.scalars(
            select(OrganizationInvitationRow)
            .where(
                OrganizationInvitationRow.user_id == user_id,
                OrganizationInvitationRow.accepted_at.is_(None),
                OrganizationInvitationRow.expires_at > datetime.now(UTC),
            )
            .order_by(OrganizationInvitationRow.created_at, OrganizationInvitationRow.id)
        )
        return tuple(self._invitation(row) for row in rows)

    async def list_my_invitations(
        self, user_id: UUID, *, after: UUID | None, limit: int
    ) -> MyOrganizationInvitationsResult:
        from datetime import UTC, datetime

        statement = select(OrganizationInvitationRow).where(
            OrganizationInvitationRow.user_id == user_id,
            OrganizationInvitationRow.accepted_at.is_(None),
            OrganizationInvitationRow.expires_at > datetime.now(UTC),
        )
        if after is not None:
            statement = statement.where(OrganizationInvitationRow.id > after)
        rows = tuple(
            await self._session.scalars(
                statement.order_by(OrganizationInvitationRow.id).limit(limit + 1)
            )
        )
        has_more = len(rows) > limit
        return MyOrganizationInvitationsResult(
            items=tuple(
                OrganizationInvitationResult(
                    invitation_id=item.id,
                    organization_id=item.organization_id,
                    role=item.role,
                    expires_at=item.expires_at,
                )
                for item in rows[:limit]
            ),
            has_more=has_more,
        )

    async def get_invitation_for_update(self, invitation_id: UUID) -> OrganizationInvitation | None:
        row = await self._session.scalar(
            select(OrganizationInvitationRow)
            .join(
                OrganizationRow,
                (OrganizationRow.id == OrganizationInvitationRow.organization_id)
                & OrganizationRow.active.is_(True),
            )
            .where(OrganizationInvitationRow.id == invitation_id)
            .with_for_update()
        )
        return None if row is None else self._invitation(row)

    async def invitation_organization_id(self, invitation_id: UUID) -> UUID | None:
        return cast(
            UUID | None,
            await self._session.scalar(
                select(OrganizationInvitationRow.organization_id).where(
                    OrganizationInvitationRow.id == invitation_id
                )
            ),
        )

    async def get_membership_for_update(
        self, organization_id: UUID, user_id: UUID
    ) -> OrganizationMembership | None:
        row = await self._session.scalar(
            select(OrganizationMembershipRow)
            .where(
                OrganizationMembershipRow.organization_id == organization_id,
                OrganizationMembershipRow.user_id == user_id,
            )
            .with_for_update()
        )
        return (
            None
            if row is None
            else OrganizationMembership(
                organization_id=row.organization_id,
                user_id=row.user_id,
                role=OrganizationRole(row.role),
                joined_at=row.joined_at,
                active=row.active,
            )
        )

    async def list_members(self, organization_id: UUID) -> tuple[OrganizationMembership, ...]:
        rows = await self._session.scalars(
            select(OrganizationMembershipRow)
            .where(
                OrganizationMembershipRow.organization_id == organization_id,
                OrganizationMembershipRow.active.is_(True),
            )
            .order_by(OrganizationMembershipRow.user_id)
        )
        return tuple(self._membership_from_row(row) for row in rows)

    async def list_member_page(
        self, organization_id: UUID, *, after: UUID | None, limit: int
    ) -> tuple[OrganizationMembership, ...]:
        statement = select(OrganizationMembershipRow).where(
            OrganizationMembershipRow.organization_id == organization_id,
            OrganizationMembershipRow.active.is_(True),
        )
        if after is not None:
            statement = statement.where(OrganizationMembershipRow.user_id > after)
        rows = await self._session.scalars(
            statement.order_by(OrganizationMembershipRow.user_id).limit(limit)
        )
        return tuple(self._membership_from_row(row) for row in rows)

    @staticmethod
    def _membership_from_row(row: OrganizationMembershipRow) -> OrganizationMembership:
        return OrganizationMembership(
            organization_id=row.organization_id,
            user_id=row.user_id,
            role=OrganizationRole(row.role),
            joined_at=row.joined_at,
            active=row.active,
        )

    async def save_membership(self, membership: OrganizationMembership) -> bool:
        result = await self._session.execute(
            update(OrganizationMembershipRow)
            .where(
                OrganizationMembershipRow.organization_id == membership.organization_id,
                OrganizationMembershipRow.user_id == membership.user_id,
                OrganizationMembershipRow.active.is_(True),
            )
            .values(role=membership.role.value)
            .returning(OrganizationMembershipRow.user_id)
        )
        return result.scalar_one_or_none() is not None

    async def accept_invitation(
        self, invitation: OrganizationInvitation, membership: OrganizationMembership
    ) -> None:
        await self._session.execute(
            update(OrganizationInvitationRow)
            .where(
                OrganizationInvitationRow.id == invitation.id,
                OrganizationInvitationRow.accepted_at.is_(None),
            )
            .values(accepted_at=invitation.accepted_at)
        )
        await self._session.execute(
            insert(OrganizationMembershipRow)
            .values(
                organization_id=membership.organization_id,
                user_id=membership.user_id,
                role=membership.role.value,
                joined_at=membership.joined_at,
                active=True,
            )
            .on_conflict_do_update(
                index_elements=[
                    OrganizationMembershipRow.organization_id,
                    OrganizationMembershipRow.user_id,
                ],
                set_={"role": membership.role.value, "active": True},
            )
        )

    async def owner_membership_facts(self, user_id: UUID) -> tuple[OrganizationOwnerFact, ...]:
        organizations = tuple(
            await self._session.scalars(
                select(OrganizationMembershipRow.organization_id)
                .where(
                    OrganizationMembershipRow.user_id == user_id,
                    OrganizationMembershipRow.role == OrganizationRole.OWNER.value,
                    OrganizationMembershipRow.active.is_(True),
                )
                .order_by(OrganizationMembershipRow.organization_id)
            )
        )
        if not organizations:
            return ()
        await self._session.scalars(
            select(OrganizationRow.id)
            .where(OrganizationRow.id.in_(organizations))
            .order_by(OrganizationRow.id)
            .with_for_update()
        )
        owner_rows = await self._session.execute(
            select(
                OrganizationMembershipRow.organization_id, OrganizationMembershipRow.user_id
            ).where(
                OrganizationMembershipRow.organization_id.in_(organizations),
                OrganizationMembershipRow.role == OrganizationRole.OWNER.value,
                OrganizationMembershipRow.active.is_(True),
            )
        )
        owner_pairs = owner_rows.all()
        active_owner_ids = await self._identity_users.active_user_ids(
            tuple(user_id for _organization_id, user_id in owner_pairs)
        )
        counts: dict[UUID, int] = {}
        for organization_id, owner_id in owner_pairs:
            if owner_id in active_owner_ids:
                counts[organization_id] = counts.get(organization_id, 0) + 1
        return tuple(
            OrganizationOwnerFact(
                organization_id=organization_id,
                member_role=OrganizationRole.OWNER.value,
                active_owner_count=counts.get(organization_id, 0),
            )
            for organization_id in organizations
        )

    async def demote_owner_memberships(self, user_id: UUID) -> None:
        await self._session.execute(
            update(OrganizationMembershipRow)
            .where(
                OrganizationMembershipRow.user_id == user_id,
                OrganizationMembershipRow.role == OrganizationRole.OWNER.value,
            )
            .values(role=OrganizationRole.ADMIN.value)
        )

    @staticmethod
    def _invitation(row: OrganizationInvitationRow) -> OrganizationInvitation:
        return OrganizationInvitation(
            id=row.id,
            organization_id=row.organization_id,
            user_id=row.user_id,
            role=OrganizationRole(row.role),
            invited_by=row.invited_by,
            created_at=row.created_at,
            expires_at=row.expires_at,
            accepted_at=row.accepted_at,
        )
