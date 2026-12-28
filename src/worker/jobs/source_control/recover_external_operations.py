"""Repair durable repository source preparation wake-ups."""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.messages.source_control import (
    PrivateRepositoryCreationRequested,
    SourceImportRequested,
)
from hub.domain.source_control.repository_creation import RepositoryCreationStatus
from hub.domain.source_control.source_import import SourceImportStatus
from hub.infra.persistence.database_time import database_now
from hub.infra.persistence.models.external_source_operations import (
    PrivateRepositoryCreationRow,
    SourceImportArchiveRow,
    SourceImportRow,
)
from worker.persistence.outbox import WorkerTransactionalOutbox


class RecoverExternalSourceOperationsJob:
    """Rearm accepted operations whose worker was interrupted after publication."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def execute(self, *, cooldown: timedelta = timedelta(seconds=30)) -> int:
        async with self._sessions() as session, session.begin():
            now = await database_now(session, clock="wall")
            creation_ids = await session.scalars(
                select(PrivateRepositoryCreationRow.id)
                .where(
                    PrivateRepositoryCreationRow.status == RepositoryCreationStatus.PENDING.value
                )
                .order_by(PrivateRepositoryCreationRow.created_at)
                .limit(100)
            )
            import_ids = await session.scalars(
                select(SourceImportRow.id)
                .join(
                    SourceImportArchiveRow,
                    SourceImportArchiveRow.import_id == SourceImportRow.id,
                )
                .where(SourceImportRow.status == SourceImportStatus.PENDING.value)
                .order_by(SourceImportRow.created_at)
                .limit(100)
            )
            outbox = WorkerTransactionalOutbox(session)
            recovered = 0
            for creation_id in creation_ids:
                recovered += int(
                    await outbox.rearm(
                        PrivateRepositoryCreationRequested(creation_id), now=now, cooldown=cooldown
                    )
                )
            for import_id in import_ids:
                recovered += int(
                    await outbox.rearm(SourceImportRequested(import_id), now=now, cooldown=cooldown)
                )
            return recovered
