"""Persist Worker requests for Hub-owned transitions in the shared outbox."""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ownlayer_contracts import ExecutionMessage
from shared.outbox.repository import enqueue_outbox_message


class SQLAlchemyWorkerBusinessRequests:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def publish(self, message: ExecutionMessage) -> None:
        async with self._sessions() as session, session.begin():
            await enqueue_outbox_message(
                session,
                message.topic,
                message.payload,
                message_id=message.message_id,
            )
