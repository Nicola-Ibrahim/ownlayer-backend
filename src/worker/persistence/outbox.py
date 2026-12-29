"""Persist Hub messages inside worker-owned database transactions."""

from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from hub.messages import ExecutionMessage
from shared.outbox.repository import enqueue_or_rearm_outbox_message, enqueue_outbox_message
from worker.jobs.outbox_contracts import WorkerOutbox


class WorkerTransactionalOutbox(WorkerOutbox):
    """Persist worker-triggered messages inside the current transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def schedule(
        self, message: ExecutionMessage, *, available_at: datetime | None = None
    ) -> None:
        await enqueue_outbox_message(
            self._session,
            message.topic,
            message.payload,
            message_id=message.message_id,
            available_at=available_at,
        )

    async def rearm(self, message: ExecutionMessage, *, now: datetime, cooldown: timedelta) -> bool:
        return await enqueue_or_rearm_outbox_message(
            self._session,
            message.topic,
            message.payload,
            message.message_id,
            now=now,
            cooldown=cooldown,
        )
