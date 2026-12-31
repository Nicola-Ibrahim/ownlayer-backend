"""Identity beta invitation persistence."""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from identity.application.interfaces.invitations import BetaInvitationRepository
from identity.domain.user.beta_invitation import BetaInvitation
from identity.domain.user.username import Username
from identity.infra.persistence.models.user import BetaInvitationRow


class SQLAlchemyBetaInvitationRepository(BetaInvitationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, invitation: BetaInvitation) -> None:
        existing = await self._session.scalar(
            select(BetaInvitationRow)
            .where(
                BetaInvitationRow.username == invitation.username.value,
                BetaInvitationRow.accepted_at.is_(None),
            )
            .with_for_update()
        )
        if existing is None:
            existing = BetaInvitationRow(id=invitation.id, username=invitation.username.value)
            self._session.add(existing)
        existing.id = invitation.id
        existing.token_digest = invitation.token_digest
        existing.created_at = invitation.created_at
        existing.expires_at = invitation.expires_at
        existing.accepted_at = None
        await self._session.flush()

    async def get_by_digest_for_update(self, token_digest: str) -> BetaInvitation | None:
        row = await self._session.scalar(
            select(BetaInvitationRow)
            .where(
                BetaInvitationRow.token_digest == token_digest,
                BetaInvitationRow.accepted_at.is_(None),
                BetaInvitationRow.expires_at > datetime.now(UTC),
            )
            .with_for_update()
        )
        if row is None:
            return None
        return BetaInvitation(
            id=row.id,
            username=Username(row.username),
            token_digest=row.token_digest,
            created_at=row.created_at,
            expires_at=row.expires_at,
            accepted_at=row.accepted_at,
        )

    async def save(self, invitation: BetaInvitation) -> None:
        row = await self._session.get(BetaInvitationRow, invitation.id, with_for_update=True)
        if row is None or row.accepted_at is not None:
            raise RuntimeError("Beta invitation must be locked before it is consumed")
        row.accepted_at = invitation.accepted_at
