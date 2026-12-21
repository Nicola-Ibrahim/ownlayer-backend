"""Aggregate persistence and claim-fenced execution storage for source preparation."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.interfaces.source_control import GitHubInstallation
from hub.application.interfaces.source_preparation import (
    SourcePreparationClaim,
    SourcePreparationExecutionQueue,
    SourcePreparationRepository,
)
from hub.application.messages.source_control import SourcePreparationRequested
from hub.application.shared.errors import ledger_unavailable
from hub.domain.source_control.repository import RepositorySlug
from hub.domain.source_control.source_preparation import SourcePreparation, SourcePreparationStatus
from hub.infra.persistence.models.source_control import RepositoryRow, SourceControlConnectionRow
from hub.infra.persistence.models.source_preparation import SourcePreparationRow
from hub.infra.persistence.outbox import enqueue_hub_message
from hub.infra.persistence.source_preparation_mapping import (
    source_preparation_from_row,
    source_preparation_values,
)


class SQLAlchemySourcePreparationRepository(SourcePreparationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        value = await self._session.scalar(select(func.clock_timestamp()))
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise RuntimeError("Database clock returned an invalid timestamp")
        return value.astimezone(UTC)

    async def get(self, *, project_id: UUID, preparation_id: UUID) -> SourcePreparation | None:
        try:
            row = await self._session.scalar(
                select(SourcePreparationRow).where(
                    SourcePreparationRow.project_id == project_id,
                    SourcePreparationRow.id == preparation_id,
                )
            )
            return None if row is None else source_preparation_from_row(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_active(
        self, *, project_id: UUID, repository_id: UUID
    ) -> SourcePreparation | None:
        try:
            row = await self._session.scalar(
                select(SourcePreparationRow)
                .where(
                    SourcePreparationRow.project_id == project_id,
                    SourcePreparationRow.repository_id == repository_id,
                    SourcePreparationRow.status.in_(
                        (
                            SourcePreparationStatus.PENDING.value,
                            SourcePreparationStatus.RUNNING.value,
                        )
                    ),
                )
                .order_by(SourcePreparationRow.created_at.desc())
                .limit(1)
            )
            return None if row is None else source_preparation_from_row(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def add(self, preparation: SourcePreparation) -> bool:
        try:
            result = await self._session.execute(
                insert(SourcePreparationRow)
                .values(**source_preparation_values(preparation))
                .on_conflict_do_nothing()
                .returning(SourcePreparationRow.id)
            )
            return result.scalar_one_or_none() is not None
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error


class SQLAlchemySourcePreparationExecutionQueue(SourcePreparationExecutionQueue):
    _CLAIM_DURATION = timedelta(minutes=10)

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
    ) -> None:
        self._sessions = sessions

    async def claim_candidate(
        self, *, preparation_id: UUID, generation: int
    ) -> SourcePreparationClaim | None:
        try:
            async with self._sessions() as session, session.begin():
                now = await self._database_now(session)
                row = await session.scalar(
                    select(SourcePreparationRow)
                    .where(
                        SourcePreparationRow.id == preparation_id,
                        SourcePreparationRow.generation == generation,
                        or_(
                            and_(
                                SourcePreparationRow.status
                                == SourcePreparationStatus.PENDING.value,
                                SourcePreparationRow.next_attempt_at <= now,
                            ),
                            and_(
                                SourcePreparationRow.status
                                == SourcePreparationStatus.RUNNING.value,
                                SourcePreparationRow.claim_expires_at <= now,
                            ),
                        ),
                    )
                    .with_for_update(skip_locked=True)
                )
                if row is None:
                    return None
                preparation = source_preparation_from_row(row)
                if preparation.deadline_at <= now or preparation.attempts >= 3:
                    expired = preparation.expire(now=now)
                    await self._session_apply(session, expired)
                    return None
                token = uuid4()
                claimed = preparation.claim(token=token, now=now, duration=self._CLAIM_DURATION)
                await self._session_apply(session, claimed)
                repository_row = await session.scalar(
                    select(RepositoryRow).where(
                        RepositoryRow.project_id == claimed.project_id,
                        RepositoryRow.id == claimed.repository_id,
                        RepositoryRow.connected.is_(True),
                    )
                )
                if repository_row is None:
                    return SourcePreparationClaim(
                        claimed, token, None, None, "repository_disconnected"
                    )
                connector = await session.scalar(
                    select(SourceControlConnectionRow).where(
                        SourceControlConnectionRow.project_id == claimed.project_id,
                        SourceControlConnectionRow.id == repository_row.connector_id,
                        SourceControlConnectionRow.connected.is_(True),
                        SourceControlConnectionRow.provider == "github",
                    )
                )
                if connector is None:
                    return SourcePreparationClaim(
                        claimed, token, None, None, "connector_disconnected"
                    )
                if connector.installation_id is None:
                    return SourcePreparationClaim(
                        claimed, token, None, None, "connector_credentials_unavailable"
                    )
                return SourcePreparationClaim(
                    claimed,
                    token,
                    RepositorySlug(repository_row.slug),
                    GitHubInstallation(connector.installation_id),
                )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def persist_transition(
        self,
        *,
        expected: SourcePreparationClaim,
        updated: SourcePreparation,
        available_at: datetime | None,
    ) -> bool:
        try:
            async with self._sessions() as session, session.begin():
                row = await session.scalar(
                    select(SourcePreparationRow)
                    .where(
                        SourcePreparationRow.project_id == expected.preparation.project_id,
                        SourcePreparationRow.id == expected.preparation.id,
                    )
                    .with_for_update()
                )
                if (
                    row is None
                    or source_preparation_from_row(row) != expected.preparation
                    or updated.id != expected.preparation.id
                    or updated.project_id != expected.preparation.project_id
                    or updated.repository_id != expected.preparation.repository_id
                    or updated.version != expected.preparation.version + 1
                    or (updated.status is SourcePreparationStatus.PENDING)
                    != (available_at is not None)
                ):
                    return False
                await self._session_apply(session, updated)
                if available_at is not None:
                    await enqueue_hub_message(
                        session,
                        SourcePreparationRequested(updated.id, updated.generation),
                        available_at=available_at,
                    )
                return True
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def recoverable(self, *, limit: int = 100) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        try:
            async with self._sessions() as session:
                now = await self._database_now(session)
                rows = await session.execute(
                    select(SourcePreparationRow.id, SourcePreparationRow.generation)
                    .where(
                        or_(
                            and_(
                                SourcePreparationRow.status
                                == SourcePreparationStatus.PENDING.value,
                                SourcePreparationRow.next_attempt_at <= now,
                            ),
                            and_(
                                SourcePreparationRow.status
                                == SourcePreparationStatus.RUNNING.value,
                                SourcePreparationRow.claim_expires_at <= now,
                            ),
                            SourcePreparationRow.deadline_at <= now,
                        )
                    )
                    .order_by(SourcePreparationRow.next_attempt_at, SourcePreparationRow.id)
                    .limit(batch_size)
                )
                return tuple((item_id, int(item_generation)) for item_id, item_generation in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    @staticmethod
    async def _session_apply(session: AsyncSession, preparation: SourcePreparation) -> None:
        await session.execute(
            update(SourcePreparationRow)
            .where(SourcePreparationRow.id == preparation.id)
            .values(**source_preparation_values(preparation))
        )

    @staticmethod
    async def _database_now(session: AsyncSession) -> datetime:
        value = await session.scalar(select(func.clock_timestamp()))
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise RuntimeError("Database clock returned an invalid timestamp")
        return value.astimezone(UTC)
