"""Enqueue outbox messages inside a caller-owned database transaction."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from shared.outbox.model import OutboxMessage, OutboxStatus


async def enqueue_outbox_message(
    session: AsyncSession,
    topic: str,
    payload: Mapping[str, Any],
    *,
    message_id: UUID | None = None,
    available_at: datetime | None = None,
) -> UUID:
    """Insert a message in the caller-owned transaction without replacing duplicates."""
    if not topic or len(topic) > 200:
        raise ValueError("Outbox topic must contain between 1 and 200 characters")
    identifier = message_id if message_id is not None else uuid4()
    values: dict[str, Any] = {"id": identifier, "topic": topic, "payload": dict(payload)}
    if available_at is not None:
        values["available_at"] = available_at
    statement = (
        insert(OutboxMessage)
        .values(**values)
        .on_conflict_do_nothing(index_elements=[OutboxMessage.id])
    )
    await session.execute(statement)
    return identifier


async def enqueue_or_rearm_outbox_message(
    session: AsyncSession,
    topic: str,
    payload: Mapping[str, Any],
    message_id: UUID,
    *,
    now: datetime,
    cooldown: timedelta,
) -> bool:
    """Atomically insert or rearm a published message after the recovery cooldown."""
    if not topic or len(topic) > 200:
        raise ValueError("Outbox topic must contain between 1 and 200 characters")
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if cooldown <= timedelta(0):
        raise ValueError("cooldown must be positive")

    rearm_before = now - cooldown
    statement = (
        insert(OutboxMessage)
        .values(id=message_id, topic=topic, payload=dict(payload), available_at=now)
        .on_conflict_do_update(
            index_elements=[OutboxMessage.id],
            set_={
                "status": OutboxStatus.PENDING,
                "available_at": now,
                "published_at": None,
                "last_error_code": None,
                "claim_token": None,
                "claim_expires_at": None,
            },
            where=(
                (OutboxMessage.status == OutboxStatus.PUBLISHED)
                & (OutboxMessage.published_at <= rearm_before)
            ),
        )
        .returning(OutboxMessage.id)
    )
    result = await session.execute(statement)
    return result.scalar_one_or_none() is not None
