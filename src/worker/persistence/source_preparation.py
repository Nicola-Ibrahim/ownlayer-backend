"""Claim-fenced execution persistence for source preparations."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.source_control.repository import RepositorySlug
from hub.domain.source_control.source_preparation import SourcePreparation, SourcePreparationStatus
from shared.contracts.hub.source_control import SourcePreparationRequested
from shared.db.database_time import database_now
from shared.infra.persistence.hub.source_control.models import (
    RepositoryRow,
    SourceControlConnectionRow,
)
from shared.infra.persistence.hub.source_control.preparation_mapping import (
    source_preparation_from_row,
    source_preparation_values,
)
from shared.infra.persistence.hub.source_control.preparation_models import SourcePreparationRow
from shared.outbox.repository import enqueue_outbox_message
from worker.jobs.source_control.contracts import (
    GitHubInstallation,
    SourcePreparationClaim,
    SourcePreparationExecutionQueue,
)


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
        async with self._sessions() as session, session.begin():
            now = await database_now(session, clock="wall")
            row = await session.scalar(
                select(SourcePreparationRow)
                .where(
                    SourcePreparationRow.id == preparation_id,
                    SourcePreparationRow.generation == generation,
                    or_(
                        and_(
                            SourcePreparationRow.status == SourcePreparationStatus.PENDING.value,
                            SourcePreparationRow.next_attempt_at <= now,
                        ),
                        and_(
                            SourcePreparationRow.status == SourcePreparationStatus.RUNNING.value,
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
                return SourcePreparationClaim(claimed, token, None, None, "repository_disconnected")
            connector = await session.scalar(
                select(SourceControlConnectionRow).where(
                    SourceControlConnectionRow.project_id == claimed.project_id,
                    SourceControlConnectionRow.id == repository_row.connector_id,
                    SourceControlConnectionRow.connected.is_(True),
                    SourceControlConnectionRow.provider == "github",
                )
            )
            if connector is None:
                return SourcePreparationClaim(claimed, token, None, None, "connector_disconnected")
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

    async def persist_transition(
        self,
        *,
        expected: SourcePreparationClaim,
        updated: SourcePreparation,
        available_at: datetime | None,
    ) -> bool:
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
                or (updated.status is SourcePreparationStatus.PENDING) != (available_at is not None)
            ):
                return False
            await self._session_apply(session, updated)
            if available_at is not None:
                _outbox_message = SourcePreparationRequested(updated.id, updated.generation)
                await enqueue_outbox_message(
                    session,
                    _outbox_message.topic,
                    _outbox_message.payload(),
                    message_id=_outbox_message.message_id,
                    available_at=available_at,
                )
            return True

    async def recoverable(self, *, limit: int = 100) -> tuple[tuple[UUID, int], ...]:
        batch_size = min(max(limit, 1), 500)
        async with self._sessions() as session:
            now = await database_now(session, clock="wall")
            rows = await session.execute(
                select(SourcePreparationRow.id, SourcePreparationRow.generation)
                .where(
                    or_(
                        and_(
                            SourcePreparationRow.status == SourcePreparationStatus.PENDING.value,
                            SourcePreparationRow.next_attempt_at <= now,
                        ),
                        and_(
                            SourcePreparationRow.status == SourcePreparationStatus.RUNNING.value,
                            SourcePreparationRow.claim_expires_at <= now,
                        ),
                        and_(
                            SourcePreparationRow.status.in_(
                                (
                                    SourcePreparationStatus.PENDING.value,
                                    SourcePreparationStatus.RUNNING.value,
                                )
                            ),
                            SourcePreparationRow.deadline_at <= now,
                        ),
                    )
                )
                .order_by(SourcePreparationRow.next_attempt_at, SourcePreparationRow.id)
                .limit(batch_size)
            )
            return tuple((item_id, int(item_generation)) for item_id, item_generation in rows)

    @staticmethod
    async def _session_apply(session: AsyncSession, preparation: SourcePreparation) -> None:
        await session.execute(
            update(SourcePreparationRow)
            .where(SourcePreparationRow.id == preparation.id)
            .values(**source_preparation_values(preparation))
        )
