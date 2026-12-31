"""Publish Backend outbox commands using the public TaskIQ wire format."""

import asyncio
import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker
from taskiq import AsyncBroker
from taskiq.kicker import AsyncKicker

from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_TOPIC,
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    IMAGE_BUILD_CANCEL_TOPIC,
    IMAGE_BUILD_TOPIC,
    IMAGE_BUILD_WORKFLOW_TOPIC,
    PREVIEW_CLEANUP_TOPIC,
    PREVIEW_DEPLOY_TOPIC,
)
from ownlayer_contracts.hosting import (
    HOSTING_CONFIGURATION_PUBLISH_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_TOPIC,
    HOSTING_DELIVERY_DISCONNECT_TOPIC,
)
from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_RESULT_TOPIC,
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_RESULT_TOPIC,
    SERVER_VERIFY_V2_TOPIC,
    TERRAFORM_APPLY_TOPIC,
    TERRAFORM_PLAN_TOPIC,
    TERRAFORM_RESULT_TOPIC,
)
from ownlayer_contracts.resources import RESOURCE_OPERATION_TOPIC
from ownlayer_contracts.source_control import (
    PRIVATE_REPOSITORY_CREATION_TOPIC,
    SOURCE_IMPORT_TOPIC,
    SOURCE_PREPARATION_TOPIC,
)
from shared.db.engine import create_async_database_engine
from shared.db.settings import DatabaseSettings
from shared.messaging.rabbitmq import RabbitMQSettings, make_task_broker
from shared.outbox.relay import OutboxRelay, serve_relay_loop
from shared.outbox.settings import OutboxRelaySettings

_LOGGER = logging.getLogger(__name__)
_INFRASTRUCTURE_TOPICS = frozenset(
    {
        SERVER_CONFIGURE_TOPIC,
        SERVER_VERIFY_V2_TOPIC,
        TERRAFORM_APPLY_TOPIC,
        TERRAFORM_PLAN_TOPIC,
    }
)
_APPLICATION_TOPICS = frozenset(
    {
        APPLICATION_DEPLOY_TOPIC,
        APPLICATION_DEPLOY_WORKFLOW_TOPIC,
        HOSTING_CONFIGURATION_PUBLISH_TOPIC,
        HOSTING_DELIVERY_CONFIGURE_TOPIC,
        HOSTING_DELIVERY_DISCONNECT_TOPIC,
        IMAGE_BUILD_CANCEL_TOPIC,
        IMAGE_BUILD_TOPIC,
        IMAGE_BUILD_WORKFLOW_TOPIC,
        PREVIEW_CLEANUP_TOPIC,
        PREVIEW_DEPLOY_TOPIC,
        PRIVATE_REPOSITORY_CREATION_TOPIC,
        RESOURCE_OPERATION_TOPIC,
        SOURCE_IMPORT_TOPIC,
        SOURCE_PREPARATION_TOPIC,
    }
)


class TaskiqCommandPublisher:
    """Route Backend commands through the shared TaskIQ broker contract."""

    def __init__(self, application_broker: AsyncBroker, infrastructure_broker: AsyncBroker) -> None:
        self._application_broker = application_broker
        self._infrastructure_broker = infrastructure_broker

    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: UUID) -> None:
        if topic in {
            SERVER_VERIFY_RESULT_TOPIC,
            SERVER_CONFIGURE_RESULT_TOPIC,
            TERRAFORM_RESULT_TOPIC,
        }:
            raise ValueError("Backend command relay cannot publish trusted result messages")
        if topic in _INFRASTRUCTURE_TOPICS:
            broker = self._infrastructure_broker
        elif topic in _APPLICATION_TOPICS:
            broker = self._application_broker
        else:
            raise ValueError(f"Unsupported Backend command topic: {topic}")
        await (
            AsyncKicker(topic, broker, labels={}).with_task_id(str(message_id)).kiq(**dict(payload))
        )


async def run() -> None:
    """Claim and publish Backend-owned command outbox rows."""
    database = DatabaseSettings()  # type: ignore[call-arg]
    rabbit = RabbitMQSettings()
    relay_settings = OutboxRelaySettings()
    engine = create_async_database_engine(
        database.database_url.get_secret_value(),
        database.database_connect_timeout,
        pool_size=database.database_pool_size,
        max_overflow=database.database_max_overflow,
        pool_timeout=database.database_pool_timeout,
        pool_recycle=database.database_pool_recycle_seconds,
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    application_broker = make_task_broker(
        rabbit,
        rabbit.queue_name,
        retry_count=5,
        retry_delay_seconds=5,
        retry_max_delay_seconds=120,
        include_delay_queue=False,
    )
    infrastructure_broker = make_task_broker(
        rabbit,
        rabbit.infrastructure_queue_name,
        retry_count=5,
        retry_delay_seconds=5,
        retry_max_delay_seconds=120,
        include_delay_queue=False,
    )
    try:
        relay = OutboxRelay(
            sessions,
            TaskiqCommandPublisher(application_broker, infrastructure_broker),
            batch_size=relay_settings.outbox_batch_size,
            lease=timedelta(seconds=relay_settings.outbox_lease_seconds),
            retry_delay=timedelta(seconds=relay_settings.outbox_retry_delay_seconds),
        )
        await serve_relay_loop(
            relay,
            poll_interval=relay_settings.outbox_poll_interval_seconds,
            brokers=(application_broker, infrastructure_broker),
        )
    except Exception:
        _LOGGER.exception("Backend command relay stopped after an unhandled error")
        raise
    finally:
        await engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())


if __name__ == "__main__":
    main()
