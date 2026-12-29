"""Independent PostgreSQL outbox relay process."""

import asyncio
import logging
import signal
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from dishka import AsyncContainer, make_async_container
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.messages.infrastructure import (
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_TOPIC,
    SERVER_VERIFY_V2_TOPIC,
    TERRAFORM_APPLY_TOPIC,
    TERRAFORM_PLAN_TOPIC,
)
from shared.db.providers import DatabaseProvider, ExternalDatabase
from shared.db.settings import DatabaseSettings
from shared.outbox.model import OutboxMessage, OutboxStatus
from shared.runtime import RuntimeContext
from worker.brokers import application_broker, infrastructure_broker
from worker.settings import TaskiqSettings
from worker.tasks import load_task_modules

_LOGGER = logging.getLogger(__name__)
_INFRASTRUCTURE_TOPICS = frozenset(
    {
        SERVER_VERIFY_TOPIC,
        SERVER_VERIFY_V2_TOPIC,
        SERVER_CONFIGURE_TOPIC,
        TERRAFORM_PLAN_TOPIC,
        TERRAFORM_APPLY_TOPIC,
    }
)


def find_execution_task(topic: str) -> Any | None:
    """Resolve one task from its owning local registry, without global fallback."""
    owner = infrastructure_broker if topic in _INFRASTRUCTURE_TOPICS else application_broker
    other = application_broker if owner is infrastructure_broker else infrastructure_broker
    task = owner.local_task_registry.get(topic)
    if topic in other.local_task_registry:
        raise ValueError("Ambiguous outbox task topic registration")
    return task


class OutboxPublisher(Protocol):
    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: UUID) -> None: ...


@dataclass(frozen=True)
class RelayResult:
    claimed: int
    published: int
    failed: int


class TaskiqOutboxPublisher:
    """Publish a durable message through its registered TaskIQ task."""

    def __init__(self, find_task: Callable[[str], Any | None]) -> None:
        self._find_task = find_task

    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: UUID) -> None:
        task = self._find_task(topic)
        if task is None:
            raise ValueError("Unsupported outbox task topic")
        await task.kicker().with_task_id(str(message_id)).kiq(**dict(payload))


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


async def make_outbox_relay() -> tuple[AsyncContainer, OutboxRelay, TaskiqSettings]:
    """Compose database and broker dependencies without provider credentials."""
    container = make_async_container(
        RuntimeContext(),
        DatabaseProvider(),
        context={
            DatabaseSettings: DatabaseSettings(),  # type: ignore[call-arg]
            ExternalDatabase: ExternalDatabase(),
        },
    )
    settings = TaskiqSettings()  # type: ignore[call-arg]
    load_task_modules()
    publisher = TaskiqOutboxPublisher(find_execution_task)

    sessions = await container.get(async_sessionmaker[AsyncSession])
    relay = OutboxRelay(
        sessions,
        publisher,
        batch_size=settings.outbox_batch_size,
        lease=timedelta(seconds=settings.outbox_lease_seconds),
        retry_delay=timedelta(seconds=settings.outbox_retry_delay_seconds),
    )
    return container, relay, settings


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
    """Own signal handling and broker lifecycle for a polling relay process."""
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopping.set)
    started: list[Any] = []
    try:
        for task_broker in brokers:
            await task_broker.startup()
            started.append(task_broker)
        await run_relay(relay, poll_interval=poll_interval, stopping=stopping)
    finally:
        for task_broker in reversed(started):
            try:
                await task_broker.shutdown()
            except Exception:
                _LOGGER.exception("Outbox relay broker shutdown failed")


async def serve() -> None:
    container, relay, settings = await make_outbox_relay()
    try:
        from sqlalchemy.ext.asyncio import AsyncEngine

        await container.get(AsyncEngine)
        await serve_relay_loop(
            relay,
            poll_interval=settings.outbox_poll_interval_seconds,
            brokers=(application_broker, infrastructure_broker),
        )
    except Exception:
        _LOGGER.exception("Outbox relay stopped after an unhandled error")
        raise
    finally:
        await container.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(serve())


if __name__ == "__main__":
    main()
