"""SQLAlchemy persistence for authenticated browser sessions."""

from datetime import datetime
from typing import cast
from uuid import UUID

from sqlalchemy import func, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from identity.application.interfaces.sessions import (
    SessionAuthenticationState,
    SessionRepository,
)
from identity.application.interfaces.users import UserRepository
from identity.domain.session.expiry import SessionExpiry
from identity.domain.session.session import Session
from identity.infra.persistence.models.session import SessionRow


class SQLAlchemySessionRepository(SessionRepository):
    """Persist session aggregates in the ACTION's shared database session."""

    def __init__(self, session: AsyncSession, users: UserRepository) -> None:
        self._session = session
        self._users = users
        self._locked_rows: dict[UUID, SessionRow] = {}

    @staticmethod
    def _to_session(row: SessionRow) -> Session:
        return Session(
            row.id,
            row.user_id,
            row.security_version,
            row.created_at,
            row.last_seen_at,
            SessionExpiry(row.idle_expires_at, row.absolute_expires_at),
            row.revoked_at,
        )

    async def session_authority(self, session_id: UUID) -> tuple[UUID | None, bool]:
        owner_id = await self._session.scalar(
            select(SessionRow.user_id).where(SessionRow.id == session_id)
        )
        return owner_id, owner_id is not None

    async def session_id_for_token(self, token_digest: str, user_id: UUID) -> UUID | None:
        return cast(
            UUID | None,
            await self._session.scalar(
                select(SessionRow.id).where(
                    SessionRow.token_digest == token_digest,
                    SessionRow.user_id == user_id,
                )
            ),
        )

    async def add(self, session: Session, *, token_digest: str, csrf_digest: str) -> None:
        row = SessionRow(
            id=session.id,
            user_id=session.user_id,
            token_digest=token_digest,
            csrf_digest=csrf_digest,
            security_version=session.security_version,
            created_at=session.created_at,
            last_seen_at=session.last_seen_at,
            idle_expires_at=session.expiry.idle_at,
            absolute_expires_at=session.expiry.absolute_at,
            revoked_at=session.revoked_at,
        )
        self._session.add(row)
        await self._session.flush()
        self._locked_rows[row.id] = row

    async def get_for_update(self, user_id: UUID, session_id: UUID) -> Session | None:
        row = await self._session.scalar(
            select(SessionRow)
            .where(SessionRow.user_id == user_id, SessionRow.id == session_id)
            .with_for_update()
        )
        if row is None:
            return None
        self._locked_rows[row.id] = row
        return self._to_session(row)

    async def save(self, session: Session) -> None:
        row = self._locked_rows.get(session.id)
        if session.revoked_at is not None:
            if row is None or row.user_id != session.user_id:
                raise ValueError("Session must be loaded for update before it can be revoked")
            if row.revoked_at is None:
                row.revoked_at = session.revoked_at
            return

        # A concurrent revocation must remain authoritative even when this Session
        # was reconstructed before the revocation committed.
        await self._session.execute(
            update(SessionRow)
            .where(
                SessionRow.id == session.id,
                SessionRow.user_id == session.user_id,
                SessionRow.security_version == session.security_version,
                SessionRow.revoked_at.is_(None),
                SessionRow.idle_expires_at > func.clock_timestamp(),
                SessionRow.absolute_expires_at > func.clock_timestamp(),
                SessionRow.idle_expires_at > session.last_seen_at,
                SessionRow.absolute_expires_at > session.last_seen_at,
            )
            .values(
                last_seen_at=func.greatest(SessionRow.last_seen_at, session.last_seen_at),
                idle_expires_at=func.least(
                    SessionRow.absolute_expires_at,
                    func.greatest(SessionRow.idle_expires_at, session.expiry.idle_at),
                ),
            )
        )

    async def load_authentication_state(
        self,
        *,
        token_digest: str,
        session_id: UUID,
        lock_for_mutation: bool = False,
    ) -> SessionAuthenticationState | None:
        snapshot = await self._session.scalar(
            select(SessionRow).where(
                SessionRow.token_digest == token_digest,
                SessionRow.id == session_id,
            )
        )
        if snapshot is None:
            return None
        user = await self._users.get_for_session(
            snapshot.user_id,
            lock_for_update=True,
            shared_lock=not lock_for_mutation,
        )
        if lock_for_mutation:
            row = await self._session.scalar(
                select(SessionRow)
                .where(SessionRow.id == snapshot.id, SessionRow.token_digest == token_digest)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        else:
            row = snapshot
        if row is None or row.user_id != snapshot.user_id or user is None:
            return None
        self._locked_rows[row.id] = row
        return SessionAuthenticationState(
            session=self._to_session(row),
            user=user,
            csrf_digest=row.csrf_digest,
        )

    async def update_csrf_digest(self, session_id: UUID, csrf_digest: str) -> None:
        row = self._locked_rows.get(session_id)
        if row is None:
            row = await self._session.scalar(
                select(SessionRow).where(SessionRow.id == session_id).with_for_update()
            )
            if row is not None:
                self._locked_rows[session_id] = row
        if row is None:
            raise ValueError("Session must be loaded before its CSRF digest can be updated")
        row.csrf_digest = csrf_digest

    async def revoke_all(self, user_id: UUID, now: datetime) -> int:
        result = await self._session.execute(
            update(SessionRow)
            .where(SessionRow.user_id == user_id, SessionRow.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def list_sessions(
        self,
        user_id: UUID,
        current_session_id: UUID,
        now: datetime,
        *,
        limit: int = 50,
        before: tuple[datetime, UUID] | None = None,
        current: bool | None = None,
    ) -> tuple[Session, ...]:
        query = select(SessionRow).where(
            SessionRow.user_id == user_id,
            SessionRow.revoked_at.is_(None),
            SessionRow.idle_expires_at > now,
            SessionRow.absolute_expires_at > now,
        )
        if before is not None:
            query = query.where(tuple_(SessionRow.created_at, SessionRow.id) < before)
        if current is not None:
            query = query.where(
                SessionRow.id == current_session_id
                if current
                else SessionRow.id != current_session_id
            )
        rows = (
            await self._session.scalars(
                query.order_by(SessionRow.created_at.desc(), SessionRow.id.desc()).limit(limit)
            )
        ).all()
        return tuple(self._to_session(row) for row in rows)
