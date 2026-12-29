"""Publish the Worker-owned verification result outbox to its dedicated stream."""

import asyncio
import signal
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker
from taskiq.kicker import AsyncKicker

from shared.db.engine import create_async_database_engine
from worker.brokers import server_verification_result_broker
from worker.relay import OutboxRelay
from worker.settings import ServerVerificationWorkerSettings, TaskiqSettings


class ResultPublisher:
    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: UUID) -> None:
        kicker: AsyncKicker[Any, Any] = AsyncKicker(
            topic, server_verification_result_broker, labels={}
        )
        await kicker.with_task_id(str(message_id)).kiq(**dict(payload))


async def run() -> None:
    database = ServerVerificationWorkerSettings()
    queue = TaskiqSettings()  # type: ignore[call-arg]
    if not database.enabled or database.database_url is None:
        raise RuntimeError("Worker server verification is disabled")
    engine = create_async_database_engine(database.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    relay = OutboxRelay(
        sessions,
        ResultPublisher(),
        batch_size=queue.outbox_batch_size,
        lease=timedelta(seconds=queue.outbox_lease_seconds),
        retry_delay=timedelta(seconds=queue.outbox_retry_delay_seconds),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        while not stop.is_set():
            await relay.publish_due()
            try:
                await asyncio.wait_for(stop.wait(), timeout=queue.outbox_poll_interval_seconds)
            except TimeoutError:
                pass
    finally:
        await server_verification_result_broker.shutdown()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
