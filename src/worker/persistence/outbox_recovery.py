"""Short worker-recovery transactions for transactional outbox messages."""

from collections.abc import Sequence
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ownlayer_contracts import (
    ExecutionMessage,
)
from shared.db.database_time import database_now
from shared.outbox.repository import enqueue_or_rearm_outbox_message, enqueue_outbox_message
from worker.jobs.outbox_contracts import OutboxRecovery


class SQLAlchemyOutboxRecovery(OutboxRecovery):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def rearm(self, messages: Sequence[ExecutionMessage], *, cooldown: timedelta) -> int:
        changed = 0
        async with self._sessions() as session, session.begin():
            now = await database_now(session, clock="wall")
            for message in messages:
                changed += await enqueue_or_rearm_outbox_message(
                    session,
                    message.topic,
                    message.payload,
                    message.message_id,
                    now=now,
                    cooldown=cooldown,
                )
        return changed

    async def enqueue(self, messages: Sequence[ExecutionMessage]) -> None:
        async with self._sessions() as session, session.begin():
            for message in messages:
                await enqueue_outbox_message(
                    session,
                    message.topic,
                    message.payload,
                    message_id=message.message_id,
                )
