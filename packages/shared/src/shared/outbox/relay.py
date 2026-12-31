"""Reusable PostgreSQL outbox claim, publish and retry loop."""

import asyncio
import logging
import signal
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from shared.outbox.model import OutboxMessage, OutboxStatus

_LOGGER = logging.getLogger(__name__)


class OutboxPublisher(Protocol):
    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: UUID) -> None: ...


@dataclass(frozen=True)
class RelayResult:
    claimed: int
    published: int
    failed: int


class OutboxRelay:
    """Claim rows transactionally and publish only after releasing database locks."""

    _MAX_CONCURRENT_PUBLICATIONS = 16

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        publisher: OutboxPublisher,
        *,
        batch_size: int,
        lease: timedelta,
        retry_delay: timedelta,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if lease <= timedelta(0) or retry_delay <= timedelta(0):
            raise ValueError("lease and retry_delay must be positive")
        self._sessions = sessions
        self._publisher = publisher
        self._batch_size = batch_size
        self._lease = lease
        self._retry_delay = retry_delay
        self._publish_timeout = lease / 2

    async def publish_due(self) -> RelayResult:
        claimed = 0
        published = 0
        failed = 0
        while claimed < self._batch_size:
            rows, claim_token = await self._claim(
                min(self._MAX_CONCURRENT_PUBLICATIONS, self._batch_size - claimed)
            )
            if not rows:
                break
            claimed += len(rows)
            results = await asyncio.gather(*(self._publish_one(row, claim_token) for row in rows))
            published += sum(results)
            failed += len(rows) - sum(results)
        result = RelayResult(claimed=claimed, published=published, failed=failed)
        if result.claimed:
            _LOGGER.info(
                "Outbox relay completed: claimed=%d published=%d failed=%d",
                result.claimed,
                result.published,
                result.failed,
            )
        return result

    async def _claim(self, limit: int) -> tuple[list[OutboxMessage], UUID]:
        now = datetime.now(UTC)
        claim_token = uuid4()
        async with self._sessions() as session, session.begin():
            rows = list(
                (
                    await session.scalars(
                        select(OutboxMessage)
                        .where(
                            OutboxMessage.status != OutboxStatus.PUBLISHED,
                            OutboxMessage.available_at <= now,
                            or_(
                                OutboxMessage.status == OutboxStatus.PENDING,
                                and_(
                                    OutboxMessage.status == OutboxStatus.PUBLISHING,
                                    OutboxMessage.claim_expires_at <= now,
                                ),
                            ),
                        )
                        .order_by(OutboxMessage.available_at, OutboxMessage.created_at)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            for row in rows:
                row.status = OutboxStatus.PUBLISHING
                row.claim_token = claim_token
                row.claim_expires_at = now + self._lease
                row.attempt_count = (row.attempt_count or 0) + 1
        return rows, claim_token

    async def _publish_one(self, row: OutboxMessage, claim_token: UUID) -> int:
        try:
            async with asyncio.timeout(self._publish_timeout.total_seconds()):
                await self._publisher.publish(row.topic, row.payload, row.id)
        except Exception as error:
            _LOGGER.warning(
                "Outbox publication failed for topic %s (%s); retrying with backoff",
                row.topic,
                type(error).__name__,
            )
            async with self._sessions() as session, session.begin():
                await session.execute(
                    update(OutboxMessage)
                    .where(
                        OutboxMessage.id == row.id,
                        OutboxMessage.status == OutboxStatus.PUBLISHING,
                        OutboxMessage.claim_token == claim_token,
                    )
                    .values(
                        status=OutboxStatus.PENDING,
                        claim_token=None,
                        claim_expires_at=None,
                        available_at=datetime.now(UTC) + self._retry_delay,
                        last_error_code="broker_publish_failed",
                    )
                )
            return 0
        async with self._sessions() as session, session.begin():
            result = await session.execute(
                update(OutboxMessage)
                .where(
                    OutboxMessage.id == row.id,
                    OutboxMessage.status == OutboxStatus.PUBLISHING,
                    OutboxMessage.claim_token == claim_token,
                )
                .values(
                    status=OutboxStatus.PUBLISHED,
                    claim_token=None,
                    claim_expires_at=None,
                    published_at=datetime.now(UTC),
                    last_error_code=None,
                )
                .returning(OutboxMessage.id)
            )
            return int(result.scalar_one_or_none() is not None)


async def run_relay(
    relay: OutboxRelay,
    *,
    poll_interval: float,
    stopping: asyncio.Event | None = None,
) -> None:
    """Poll continuously and yield when no durable messages are due."""
    if poll_interval <= 0:
        raise ValueError("Outbox relay poll interval must be positive")
    stop = stopping or asyncio.Event()
    _LOGGER.info("Outbox relay started")
    while not stop.is_set():
        try:
            result = await relay.publish_due()
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Outbox relay poll failed; retrying")
        else:
            if result.claimed:
                continue
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_interval)
        except TimeoutError:
            continue


async def serve_relay_loop(
    relay: OutboxRelay,
    *,
    poll_interval: float,
    brokers: tuple[Any, ...],
) -> None:
    """Run an outbox relay while owning broker startup and graceful shutdown."""
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopping.set)
    started: list[Any] = []
    try:
        for broker in brokers:
            await broker.startup()
            started.append(broker)
        await run_relay(relay, poll_interval=poll_interval, stopping=stopping)
    finally:
        for broker in reversed(started):
            try:
                await broker.shutdown()
            except Exception:
                _LOGGER.exception("Outbox relay broker shutdown failed")
