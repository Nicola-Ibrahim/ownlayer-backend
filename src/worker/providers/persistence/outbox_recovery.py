"""Short worker-recovery transactions for transactional outbox messages."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.messages import HubMessage
from shared.outbox.repository import OutboxRepository
from worker.application.interfaces.outbox import OutboxRecovery


class SQLAlchemyOutboxRecovery(OutboxRecovery):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._repository = OutboxRepository()

    async def rearm(
        self, messages: Sequence[HubMessage], *, now: datetime, cooldown: timedelta
    ) -> int:
        changed = 0
        async with self._sessions() as session, session.begin():
            for message in messages:
                changed += await self._repository.enqueue_or_rearm(
                    session,
                    message.topic,
                    message.payload(),
                    message.message_id,
                    now=now,
                    cooldown=cooldown,
                )
        return changed
