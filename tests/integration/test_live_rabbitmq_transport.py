"""Live RabbitMQ transport contracts, opt-in through PLATFORM_RABBITMQ_URL."""

import asyncio
import os
import time
from uuid import uuid4

import aio_pika
import pytest
from aio_pika import DeliveryMode, ExchangeType, Message
from taskiq.exceptions import SendTaskError
from taskiq.kicker import AsyncKicker
from taskiq_aio_pika import Exchange, Queue, QueueType

from api.result_consumer import consume_result_delivery
from backend_core.result import Result
from ownlayer_contracts.infrastructure import (
    SERVER_VERIFY_RESULT_TOPIC,
)
from shared.messaging.rabbitmq import (
    AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    DEAD_LETTER_QUEUE_NAME,
    RESULT_EXCHANGE_NAME,
    RabbitMQSettings,
    delayed_queue_arguments,
    task_queue_arguments,
)
from worker.brokers import ConfirmedAioPikaBroker, server_verification_result_broker
from worker.result_relay import ResultPublisher

RABBITMQ_URL = os.environ.get("PLATFORM_RABBITMQ_URL")
pytestmark = pytest.mark.skipif(not RABBITMQ_URL, reason="Live RabbitMQ URL is not configured")


def _broker(url: str, exchange: str, queue_name: str) -> ConfirmedAioPikaBroker:
    return ConfirmedAioPikaBroker(
        url=url,
        exchange=Exchange(name=exchange, type=ExchangeType.DIRECT),
        task_queues=[
            Queue(
                name=queue_name,
                routing_key=queue_name,
                type=QueueType.QUORUM,
                arguments=dict(AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS),
            )
        ],
        dead_letter_queue=Queue(
            name=DEAD_LETTER_QUEUE_NAME,
            routing_key=DEAD_LETTER_QUEUE_NAME,
            type=QueueType.QUORUM,
        ),
        delay_queue=Queue(
            name=f"{queue_name}.delay",
            type=QueueType.QUORUM,
            arguments=dict(AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS),
        ),
    )


def _register(broker: ConfirmedAioPikaBroker, task_name: str):
    async def dispatch(value: str) -> str:
        return value

    return broker.task(task_name=task_name)(dispatch)


async def _get_until_available(queue, *, timeout: float = 5):
    deadline = time.monotonic() + timeout
    while True:
        delivery = await queue.get(fail=False)
        if delivery is not None:
            return delivery
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError("Timed out waiting for RabbitMQ delivery")
        await asyncio.sleep(min(0.05, remaining))


def test_outbox_publications_are_confirmed_and_routed_to_separate_queues() -> None:
    async def run() -> None:
        namespace = uuid4().hex
        exchange = f"ownlayer.test.{namespace}"
        app_queue = f"test.{namespace}.application"
        infra_queue = f"test.{namespace}.infrastructure"
        app_broker = _broker(RABBITMQ_URL, exchange, app_queue)
        infra_broker = _broker(RABBITMQ_URL, exchange, infra_queue)
        app_topic = f"test.application.{namespace}"
        infra_topic = f"test.infrastructure.{namespace}"
        connection = await aio_pika.connect_robust(RABBITMQ_URL)
        channel = await connection.channel()
        try:
            await app_broker.startup()
            await infra_broker.startup()
            app_id, infra_id = uuid4(), uuid4()
            await (
                AsyncKicker(app_topic, app_broker, labels={})
                .with_task_id(str(app_id))
                .kiq(value="application")
            )
            await (
                AsyncKicker(infra_topic, infra_broker, labels={})
                .with_task_id(str(infra_id))
                .kiq(value="infrastructure")
            )
            app_delivery = await (await channel.get_queue(app_queue)).get(timeout=3, fail=True)
            infra_delivery = await (await channel.get_queue(infra_queue)).get(timeout=3, fail=True)
            assert app_delivery.headers["task_id"] == str(app_id)
            assert app_delivery.headers["task_name"] == app_topic
            assert infra_delivery.headers["task_id"] == str(infra_id)
            assert infra_delivery.headers["task_name"] == infra_topic
            await app_delivery.ack()
            await infra_delivery.ack()
        finally:
            await connection.close()
            await app_broker.shutdown()
            await infra_broker.shutdown()

    asyncio.run(run())


def test_worker_result_publisher_routes_stable_id_to_backend_result_queue() -> None:
    async def run() -> None:
        settings = RabbitMQSettings()
        connection = await aio_pika.connect_robust(RABBITMQ_URL)
        try:
            await server_verification_result_broker.startup()
            task_id = uuid4()
            await ResultPublisher().publish(
                SERVER_VERIFY_RESULT_TOPIC,
                {
                    "operation_id": str(uuid4()),
                    "generation": 1,
                    "expected_server_version": 1,
                    "outcome": "failed",
                    "attempt": 1,
                    "occurred_at": "2026-12-30T12:00:00+00:00",
                    "error_code": "probe_failed",
                    "observations": None,
                },
                task_id,
            )
            queue = await (await connection.channel()).get_queue(settings.result_queue_name)
            delivery = await _get_until_available(queue, timeout=5)
            assert delivery.headers["task_id"] == str(task_id)
            assert delivery.headers["task_name"] == SERVER_VERIFY_RESULT_TOPIC
            assert delivery.delivery_mode is DeliveryMode.PERSISTENT
            await delivery.ack()
        finally:
            await connection.close()
            await server_verification_result_broker.shutdown()

    asyncio.run(run())


def test_confirmed_publisher_raises_for_an_unroutable_task() -> None:
    async def run() -> None:
        namespace = uuid4().hex
        queue_name = f"test.{namespace}.unroutable"
        broker = _broker(RABBITMQ_URL, f"ownlayer.test.{namespace}", queue_name)
        task = _register(broker, f"test.unroutable.{namespace}")
        connection = await aio_pika.connect_robust(RABBITMQ_URL)
        try:
            await broker.startup()
            channel = await connection.channel()
            await channel.queue_delete(queue_name)
            with pytest.raises(SendTaskError) as error:
                await task.kicker().with_task_id(uuid4().hex).kiq(value="must remain pending")
            assert isinstance(error.value.__cause__, aio_pika.exceptions.PublishError)
        finally:
            await connection.close()
            await broker.shutdown()

    asyncio.run(run())


def test_broker_unavailability_fails_startup_without_acknowledging_work() -> None:
    async def run() -> None:
        broker = _broker(
            "amqp://guest:guest@127.0.0.1:1/",
            f"ownlayer.test.{uuid4().hex}",
            "unavailable",
        )
        with pytest.raises(aio_pika.exceptions.AMQPConnectionError):
            await asyncio.wait_for(broker.startup(), timeout=3)

    asyncio.run(run())


def test_unacknowledged_delivery_is_redelivered_after_consumer_channel_crash() -> None:
    async def run() -> None:
        namespace = uuid4().hex
        queue_name = f"test.{namespace}.redelivery"
        broker = _broker(RABBITMQ_URL, f"ownlayer.test.{namespace}", queue_name)
        task = _register(broker, f"test.redelivery.{namespace}")
        connection = await aio_pika.connect_robust(RABBITMQ_URL)
        try:
            await broker.startup()
            await task.kicker().with_task_id(uuid4().hex).kiq(value="redeliver")
            first_channel = await connection.channel()
            await (await first_channel.get_queue(queue_name)).get(timeout=3, fail=True)
            await first_channel.close()
            second = await (await (await connection.channel()).get_queue(queue_name)).get(
                timeout=3,
                fail=True,
            )
            assert second.redelivered is True
            await second.ack()
        finally:
            await connection.close()
            await broker.shutdown()

    asyncio.run(run())


def test_taskiq_delay_queue_releases_persistent_task_after_ttl() -> None:
    async def run() -> None:
        namespace = uuid4().hex
        queue_name = f"test.{namespace}.delayed"
        broker = _broker(RABBITMQ_URL, f"ownlayer.test.{namespace}", queue_name)
        task = _register(broker, f"test.delayed.{namespace}")
        connection = await aio_pika.connect_robust(RABBITMQ_URL)
        try:
            await broker.startup()
            started = time.monotonic()
            await task.kicker().with_task_id(uuid4().hex).with_labels(delay=1).kiq(value="later")
            queue = await (await connection.channel()).get_queue(queue_name)
            assert await queue.get(timeout=0.25, fail=False) is None
            delivery = await _get_until_available(queue, timeout=5)
            assert time.monotonic() - started >= 0.8
            assert delivery.delivery_mode is DeliveryMode.PERSISTENT
            await delivery.ack()
        finally:
            await connection.close()
            await broker.shutdown()

    asyncio.run(run())


def test_result_failure_retries_after_delay_and_invalid_message_goes_to_dlq() -> None:
    async def run() -> None:
        settings = RabbitMQSettings(
            amqp_url=RABBITMQ_URL,
            result_queue_name=f"test.results.{uuid4().hex}",
            result_retry_limit=2,
            result_retry_delay_seconds=1,
        )
        connection = await aio_pika.connect_robust(RABBITMQ_URL)
        consumer_channel = await connection.channel()
        publisher_channel = await connection.channel(
            publisher_confirms=True,
            on_return_raises=True,
        )
        result_exchange = await consumer_channel.declare_exchange(
            RESULT_EXCHANGE_NAME,
            type=ExchangeType.DIRECT,
            durable=True,
        )
        await consumer_channel.declare_queue(
            DEAD_LETTER_QUEUE_NAME,
            durable=True,
            arguments={"x-queue-type": "quorum"},
        )
        await consumer_channel.declare_queue(
            f"{settings.result_queue_name}.delay",
            durable=True,
            arguments=delayed_queue_arguments(settings.result_queue_name, RESULT_EXCHANGE_NAME),
        )
        result_queue = await consumer_channel.declare_queue(
            settings.result_queue_name,
            durable=True,
            arguments=task_queue_arguments(DEAD_LETTER_QUEUE_NAME),
        )
        await result_queue.bind(result_exchange, routing_key=settings.result_queue_name)
        dead_letters = await consumer_channel.get_queue(DEAD_LETTER_QUEUE_NAME)

        class TemporarilyUnavailable:
            calls = 0

            async def apply_server_verification_result(self, _message):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("temporary transaction failure")
                return Result.ok(None)

        execution = TemporarilyUnavailable()
        try:
            # This malformed TaskIQ envelope must be rejected and dead-lettered.
            await publisher_channel.default_exchange.publish(
                Message(
                    b"{}",
                    headers={"task_name": SERVER_VERIFY_RESULT_TOPIC},
                    delivery_mode=DeliveryMode.PERSISTENT,
                ),
                routing_key=settings.result_queue_name,
                mandatory=True,
            )
            invalid = await result_queue.get(timeout=3, fail=True)
            await consume_result_delivery(invalid, execution, publisher_channel, settings)
            dead_letter = await _get_until_available(dead_letters, timeout=5)
            assert dead_letter.headers["x-first-death-reason"] == "rejected"
            assert dead_letter.headers["x-first-death-queue"] == settings.result_queue_name
            await dead_letter.ack()

            # A temporary database error is sent to a durable TTL queue before the source is acked.
            from taskiq import TaskiqMessage
            from taskiq.serializers import JSONSerializer

            task = TaskiqMessage(
                task_id=str(uuid4()),
                task_name=SERVER_VERIFY_RESULT_TOPIC,
                labels={},
                args=[],
                kwargs={
                    "operation_id": str(uuid4()),
                    "generation": 1,
                    "expected_server_version": 1,
                    "outcome": "failed",
                    "attempt": 1,
                    "occurred_at": "2026-12-30T12:00:00+00:00",
                    "error_code": "temporary",
                    "observations": None,
                },
            )
            await publisher_channel.default_exchange.publish(
                Message(
                    JSONSerializer().dumpb(task.model_dump(mode="json")),
                    headers={"task_id": task.task_id, "task_name": task.task_name},
                    delivery_mode=DeliveryMode.PERSISTENT,
                ),
                routing_key=settings.result_queue_name,
                mandatory=True,
            )
            first_attempt = await result_queue.get(timeout=3, fail=True)
            await consume_result_delivery(first_attempt, execution, publisher_channel, settings)
            retry = await _get_until_available(result_queue, timeout=5)
            assert retry.headers["ownlayer-result-retry-count"] == 1
            await consume_result_delivery(retry, execution, publisher_channel, settings)
            assert execution.calls == 2
        finally:
            await connection.close()

    asyncio.run(run())
