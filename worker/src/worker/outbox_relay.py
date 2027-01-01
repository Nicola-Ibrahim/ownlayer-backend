"""Publish every canonical outbox message through the authoritative route map."""

import asyncio
import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker
from taskiq import AsyncBroker
from taskiq.kicker import AsyncKicker

from shared.db.engine import create_async_database_engine
from shared.db.settings import DatabaseSettings
from shared.messaging.rabbitmq import (
    RESULT_DEAD_LETTER_QUEUE_NAME,
    RabbitMQSettings,
    make_task_broker,
)
from shared.messaging.routes import (
    MessageDestination,
    exchange_for,
    queue_for_destination,
    route_for,
)
from shared.outbox.relay import OutboxRelay, serve_relay_loop
from worker.settings import TaskiqSettings

_LOGGER = logging.getLogger(__name__)


class TaskiqOutboxPublisher:
    """Publish using the broker and destination declared for a persisted topic."""

    def __init__(self, brokers: Mapping[MessageDestination, AsyncBroker]) -> None:
        self._brokers = brokers

    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: UUID) -> None:
        route = route_for(topic)
        try:
            broker = self._brokers[route.destination]
        except KeyError as error:
            raise RuntimeError(f"No publisher is configured for {route.destination}") from error
        kicker: AsyncKicker[Any, Any] = AsyncKicker(topic, broker, labels={})
        await kicker.with_task_id(str(message_id)).kiq(**dict(payload))


def _broker(
    settings: RabbitMQSettings,
    task_settings: TaskiqSettings,
    destination: MessageDestination,
    *,
    include_delay_queue: bool = False,
) -> AsyncBroker:
    url = settings.outbox_relay_amqp_url
    if url is None:
        raise RuntimeError("TASKIQ_OUTBOX_RELAY_AMQP_URL is required for the outbox relay")
    options: dict[str, Any] = {}
    if destination is MessageDestination.BACKEND_RESULTS:
        options["dead_letter_queue_name"] = RESULT_DEAD_LETTER_QUEUE_NAME
    return make_task_broker(
        url,
        queue_for_destination(destination, settings),
        retry_count=task_settings.retry_count,
        retry_delay_seconds=task_settings.retry_delay_seconds,
        retry_max_delay_seconds=task_settings.retry_max_delay_seconds,
        prefetch_count=settings.prefetch_count,
        exchange_name=exchange_for(destination),
        include_delay_queue=include_delay_queue,
        **options,
    )


async def run() -> None:
    database = DatabaseSettings()  # type: ignore[call-arg]
    rabbit = RabbitMQSettings()
    task_settings = TaskiqSettings()
    engine = create_async_database_engine(
        database.database_url.get_secret_value(),
        database.database_connect_timeout,
        pool_size=database.database_pool_size,
        max_overflow=database.database_max_overflow,
        pool_timeout=database.database_pool_timeout,
        pool_recycle=database.database_pool_recycle_seconds,
    )
    brokers = {
        destination: _broker(
            rabbit,
            task_settings,
            destination,
            include_delay_queue=destination is MessageDestination.BACKEND_RESULTS,
        )
        for destination in MessageDestination
    }
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    relay = OutboxRelay(
        sessions,
        TaskiqOutboxPublisher(brokers),
        batch_size=task_settings.outbox_batch_size,
        lease=timedelta(seconds=task_settings.outbox_lease_seconds),
        retry_delay=timedelta(seconds=task_settings.outbox_retry_delay_seconds),
    )
    try:
        await serve_relay_loop(
            relay,
            poll_interval=task_settings.outbox_poll_interval_seconds,
            brokers=tuple(brokers.values()),
        )
    except Exception:
        _LOGGER.exception("Outbox relay stopped after an unhandled error")
        raise
    finally:
        await engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())


if __name__ == "__main__":
    main()
