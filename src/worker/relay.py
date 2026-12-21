"""Independent PostgreSQL outbox relay process."""

import asyncio
import logging
import signal
from datetime import timedelta

from dishka import AsyncContainer, make_async_container
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.messages.infrastructure import (
    CUSTOMER_TERRAFORM_APPLY,
    CUSTOMER_TERRAFORM_PLAN,
    CUSTOMER_VPS_CONFIGURATION,
    CUSTOMER_VPS_VERIFICATION,
)
from shared.backend.providers import RuntimeContext
from shared.db.providers import DatabaseProvider, ExternalDatabase
from shared.db.settings import DatabaseSettings
from shared.outbox import OutboxRelay
from shared.taskiq.publisher import TaskiqOutboxPublisher
from worker.broker import broker
from worker.infrastructure_broker import broker as infrastructure_broker
from worker.settings import TaskiqSettings

_LOGGER = logging.getLogger(__name__)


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
    from worker.subscribers import (
        builds,
        deployments,
        environments,
        infrastructure,
        resources,
        source_control,
    )

    _ = builds, deployments, environments, infrastructure, resources, source_control
    infrastructure_topics = {
        CUSTOMER_VPS_VERIFICATION,
        CUSTOMER_VPS_CONFIGURATION,
        CUSTOMER_TERRAFORM_PLAN,
        CUSTOMER_TERRAFORM_APPLY,
    }
    publisher = TaskiqOutboxPublisher(
        lambda topic: (
            infrastructure_broker.find_task(topic)
            if topic in infrastructure_topics
            else broker.find_task(topic)
        )
    )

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


async def serve() -> None:
    container, relay, settings = await make_outbox_relay()
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopping.set)
    started_brokers = []
    try:
        from sqlalchemy.ext.asyncio import AsyncEngine

        await container.get(AsyncEngine)
        for task_broker in (broker, infrastructure_broker):
            await task_broker.startup()
            started_brokers.append(task_broker)
        await run_relay(
            relay,
            poll_interval=settings.outbox_poll_interval_seconds,
            stopping=stopping,
        )
    except Exception:
        _LOGGER.exception("Outbox relay stopped after an unhandled error")
        raise
    finally:
        try:
            for task_broker in reversed(started_brokers):
                try:
                    await task_broker.shutdown()
                except Exception:
                    _LOGGER.exception("Outbox relay broker shutdown failed")
        finally:
            await container.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(serve())


if __name__ == "__main__":
    main()
