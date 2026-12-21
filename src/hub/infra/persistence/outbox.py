"""Persist typed Hub messages in the caller's PostgreSQL transaction."""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.messages import HubMessage
from hub.application.shared.errors import ledger_unavailable
from shared.outbox.repository import OutboxRepository


class SQLAlchemyTransactionalOutbox(TransactionalOutbox):
    """Use the action session so domain writes and delivery intents commit together."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repository = OutboxRepository()

    async def schedule(self, message: HubMessage, *, available_at: datetime | None = None) -> None:
        try:
            await enqueue_hub_message(self._session, message, available_at=available_at)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def rearm(self, message: HubMessage, *, now: datetime, cooldown: timedelta) -> bool:
        try:
            return await self._repository.enqueue_or_rearm(
                self._session,
                message.topic,
                message.payload(),
                message.message_id,
                now=now,
                cooldown=cooldown,
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error


async def enqueue_hub_message(
    session: AsyncSession,
    message: HubMessage,
    *,
    available_at: datetime | None = None,
) -> UUID:
    return await OutboxRepository().enqueue(
        session,
        message.topic,
        message.payload(),
        message_id=message.message_id,
        available_at=available_at,
    )
