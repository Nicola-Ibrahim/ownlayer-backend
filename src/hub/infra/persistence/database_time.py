"""Validated PostgreSQL clocks used by persistence concurrency checks."""

from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def database_now(
    session: AsyncSession, *, clock: Literal["transaction", "wall"] = "transaction"
) -> datetime:
    expression = func.clock_timestamp() if clock == "wall" else func.now()
    value = await session.scalar(select(expression))
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise RuntimeError("Database clock returned an invalid timestamp")
    return value.astimezone(UTC)
