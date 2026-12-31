"""Publish Worker-owned infrastructure results to their RabbitMQ route."""

import asyncio
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker
from taskiq.kicker import AsyncKicker

from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_RESULT_TOPIC,
    CUSTOMER_DEPLOYMENT_RESULT_TOPIC,
    PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
)
from ownlayer_contracts.hosting import (
    HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
    HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
)
from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_RESULT_TOPIC,
    SERVER_VERIFY_RESULT_TOPIC,
    SERVER_VERIFY_V2_TOPIC,
    TERRAFORM_RESULT_TOPIC,
)
from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_RESULT_TOPIC,
    RESOURCE_OPERATION_TOPIC,
)
from ownlayer_contracts.source_control import (
    PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC,
    SOURCE_IMPORT_RESULT_TOPIC,
    SOURCE_PREPARATION_RESULT_TOPIC,
)
from shared.db.engine import create_async_database_engine
from shared.outbox.relay import OutboxRelay, serve_relay_loop
from worker.brokers import infrastructure_broker, server_verification_result_broker
from worker.settings import TaskiqSettings, WorkerDatabaseSettings


class ResultPublisher:
    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: UUID) -> None:
        if topic in {
            SERVER_VERIFY_RESULT_TOPIC,
            SERVER_CONFIGURE_RESULT_TOPIC,
            TERRAFORM_RESULT_TOPIC,
            RESOURCE_OPERATION_RESULT_TOPIC,
            PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC,
            SOURCE_IMPORT_RESULT_TOPIC,
            SOURCE_PREPARATION_RESULT_TOPIC,
            HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
            HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
            HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
            PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
            APPLICATION_DEPLOY_RESULT_TOPIC,
            CUSTOMER_DEPLOYMENT_RESULT_TOPIC,
        }:
            broker = server_verification_result_broker
        elif topic == SERVER_VERIFY_V2_TOPIC:
            broker = infrastructure_broker
        elif topic == RESOURCE_OPERATION_TOPIC:
            broker = infrastructure_broker
        else:
            raise ValueError("Unsupported Worker infrastructure outbox topic")
        kicker: AsyncKicker[Any, Any] = AsyncKicker(topic, broker, labels={})
        await kicker.with_task_id(str(message_id)).kiq(**dict(payload))


async def run() -> None:
    database = WorkerDatabaseSettings()  # type: ignore[call-arg]
    queue = TaskiqSettings()
    engine = create_async_database_engine(database.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    relay = OutboxRelay(
        sessions,
        ResultPublisher(),
        batch_size=queue.outbox_batch_size,
        lease=timedelta(seconds=queue.outbox_lease_seconds),
        retry_delay=timedelta(seconds=queue.outbox_retry_delay_seconds),
    )
    try:
        await serve_relay_loop(
            relay,
            poll_interval=queue.outbox_poll_interval_seconds,
            brokers=(server_verification_result_broker, infrastructure_broker),
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
