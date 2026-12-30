"""Backend-owned RabbitMQ consumer for verification result deliveries."""

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol, cast
from uuid import UUID

import aio_pika
from aio_pika import DeliveryMode, ExchangeType, Message
from aio_pika.abc import (
    AbstractChannel,
    AbstractIncomingMessage,
    AbstractQueue,
    AbstractRobustConnection,
)
from dishka import AsyncContainer
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import TaskiqMessage
from taskiq.serializers import JSONSerializer

from api.composition import make_api_container
from backend_settings import BackendSettings
from hub.application.shared.errors import HubApplicationError
from hub.messages.infrastructure import (
    SERVER_VERIFY_RESULT_TOPIC,
    ServerVerificationObservations,
    ServerVerificationOutcome,
    ServerVerificationResultMessage,
)
from hub.server_verification_contracts import ServerVerificationExecution
from shared.db.errors import DatabaseFailure
from shared.db.settings import DatabaseSettings
from shared.messaging.rabbitmq import (
    AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    DEAD_LETTER_QUEUE_NAME,
    TASK_EXCHANGE_NAME,
    RabbitMQSettings,
)
from shared.result import Result

_LOGGER = logging.getLogger(__name__)
_RETRY_HEADER = "ownlayer-result-retry-count"
_TRANSIENT_HUB_FAILURES = frozenset({"unavailable", "upstream_failure", "internal"})


class InvalidResultDelivery(ValueError):
    """The delivery cannot be interpreted as a valid public result message."""


class ResultExecution(Protocol):
    async def apply_server_verification_result(
        self, message: ServerVerificationResultMessage
    ) -> Result[None]: ...


class ScopedServerVerificationExecution:
    """Resolve application execution within a fresh Backend scope per delivery."""

    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    async def apply_server_verification_result(
        self, message: ServerVerificationResultMessage
    ) -> Result[None]:
        async with self._container() as request_scope:
            execution = cast(
                ServerVerificationExecution,
                await request_scope.get(ServerVerificationExecution),
            )
            return await execution.apply_server_verification_result(message)


def _result_message(body: bytes) -> tuple[TaskiqMessage, ServerVerificationResultMessage]:
    try:
        task = TaskiqMessage.model_validate(JSONSerializer().loadb(body))
        task.parse_labels()
        if task.task_name != SERVER_VERIFY_RESULT_TOPIC or task.args:
            raise InvalidResultDelivery("Unexpected server verification task envelope")
        values = task.kwargs
        message = ServerVerificationResultMessage(
            operation_id=UUID(str(values["operation_id"])),
            generation=int(values["generation"]),
            expected_server_version=int(values["expected_server_version"]),
            outcome=ServerVerificationOutcome(str(values["outcome"])),
            attempt=int(values["attempt"]),
            occurred_at=datetime.fromisoformat(str(values["occurred_at"])),
            error_code=(None if values.get("error_code") is None else str(values["error_code"])),
            observations=(
                None
                if values.get("observations") is None
                else ServerVerificationObservations.model_validate(values["observations"])
            ),
        )
        return task, message
    except InvalidResultDelivery:
        raise
    except (KeyError, TypeError, ValueError, ValidationError) as error:
        raise InvalidResultDelivery("Invalid server verification result delivery") from error


def _is_transient_failure(error: Exception) -> bool:
    return isinstance(error, DatabaseFailure) or (
        isinstance(error, HubApplicationError) and error.kind in _TRANSIENT_HUB_FAILURES
    )


async def apply_server_verification_result(
    task: TaskiqMessage,
    message: ServerVerificationResultMessage,
    execution: ResultExecution,
) -> None:
    """Apply a validated result through the existing Hub application boundary."""
    if task.task_name != SERVER_VERIFY_RESULT_TOPIC:
        raise InvalidResultDelivery("Unexpected server verification task name")
    result = await execution.apply_server_verification_result(message)
    if result.is_fail:
        error = result.failure.error
        if _is_transient_failure(error):
            raise RuntimeError(
                "Backend could not durably apply server verification result"
            ) from error
        raise InvalidResultDelivery("Backend rejected server verification result") from error


async def declare_result_topology(
    channel: AbstractChannel,
    settings: RabbitMQSettings,
) -> tuple[AbstractQueue, AbstractQueue]:
    """Declare the result, delayed retry, and dead-letter queues with durable bindings."""
    exchange = await channel.declare_exchange(
        TASK_EXCHANGE_NAME,
        type=ExchangeType.DIRECT,
        durable=True,
    )
    await channel.declare_queue(
        DEAD_LETTER_QUEUE_NAME,
        durable=True,
        arguments={"x-queue-type": "quorum"},
    )
    result_queue = await channel.declare_queue(
        settings.result_queue_name,
        durable=True,
        arguments={
            "x-queue-type": "quorum",
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": DEAD_LETTER_QUEUE_NAME,
            **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
        },
    )
    await result_queue.bind(exchange, routing_key=settings.result_queue_name)
    delay_queue = await channel.declare_queue(
        f"{settings.result_queue_name}.delay",
        durable=True,
        arguments={
            "x-queue-type": "quorum",
            "x-dead-letter-exchange": TASK_EXCHANGE_NAME,
            "x-dead-letter-routing-key": settings.result_queue_name,
            **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
        },
    )
    return result_queue, delay_queue


async def _retry_or_dead_letter(
    delivery: AbstractIncomingMessage,
    publish_channel: AbstractChannel,
    delay_queue_name: str,
    settings: RabbitMQSettings,
) -> None:
    raw_retries = (delivery.headers or {}).get(_RETRY_HEADER, 0)
    if isinstance(raw_retries, bool) or not isinstance(raw_retries, (int, str)):
        await delivery.reject(requeue=False)
        return
    try:
        retries = int(raw_retries)
    except ValueError:
        await delivery.reject(requeue=False)
        return
    if retries < 0:
        await delivery.reject(requeue=False)
        return
    if retries >= settings.result_retry_limit:
        await delivery.reject(requeue=False)
        return
    headers = dict(delivery.headers)
    headers[_RETRY_HEADER] = retries + 1
    await publish_channel.default_exchange.publish(
        Message(
            body=delivery.body,
            headers=headers,
            delivery_mode=DeliveryMode.PERSISTENT,
            message_id=delivery.message_id,
            correlation_id=delivery.correlation_id,
            content_type=delivery.content_type,
            expiration=timedelta(seconds=settings.result_retry_delay_seconds),
        ),
        routing_key=delay_queue_name,
        mandatory=True,
    )
    await delivery.ack()


async def consume_result_delivery(
    delivery: AbstractIncomingMessage,
    execution: ResultExecution,
    publish_channel: AbstractChannel,
    settings: RabbitMQSettings,
) -> None:
    try:
        task, message = _result_message(delivery.body)
    except InvalidResultDelivery:
        _LOGGER.warning("Dead-lettering invalid server verification result delivery")
        await delivery.reject(requeue=False)
        return
    try:
        await apply_server_verification_result(task, message, execution)
    except InvalidResultDelivery:
        _LOGGER.warning("Dead-lettering rejected server verification result")
        await delivery.reject(requeue=False)
    except Exception:
        _LOGGER.warning("Retrying server verification result after a temporary Backend failure")
        await _retry_or_dead_letter(
            delivery,
            publish_channel,
            f"{settings.result_queue_name}.delay",
            settings,
        )
    else:
        await delivery.ack()


async def run_result_consumer(
    *,
    settings: RabbitMQSettings | None = None,
    container_factory: Callable[..., AsyncContainer] = make_api_container,
) -> None:
    config = settings or RabbitMQSettings()  # type: ignore[call-arg]
    backend = BackendSettings()  # type: ignore[call-arg]
    container: AsyncContainer = container_factory(
        backend,
        DatabaseSettings(),  # type: ignore[call-arg]
        include_api_settings=False,
        include_taskiq=False,
    )
    connection: AbstractRobustConnection | None = None
    try:
        await container.get(AsyncEngine)
        execution = ScopedServerVerificationExecution(container)
        connection = await aio_pika.connect_robust(config.amqp_url.get_secret_value())
        consumer_channel = await connection.channel()
        await consumer_channel.set_qos(prefetch_count=config.prefetch_count)
        publish_channel = await connection.channel(
            publisher_confirms=True,
            on_return_raises=True,
        )
        result_queue, _delay_queue = await declare_result_topology(consumer_channel, config)
        async with result_queue.iterator() as iterator:
            async for delivery in iterator:
                await consume_result_delivery(delivery, execution, publish_channel, config)
    finally:
        if connection is not None:
            await connection.close()
        await container.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_result_consumer())


if __name__ == "__main__":
    main()
