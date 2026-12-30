"""RabbitMQ publication and Backend result acknowledgement contracts."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from taskiq import TaskiqMessage
from taskiq.serializers import JSONSerializer

from api.result_consumer import (
    InvalidResultDelivery,
    _result_message,
    consume_result_delivery,
    declare_result_topology,
)
from hub.application.shared.errors import HubApplicationError
from hub.messages.infrastructure import SERVER_VERIFY_RESULT_TOPIC
from shared.messaging.rabbitmq import (
    AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    DEAD_LETTER_QUEUE_NAME,
    TASK_EXCHANGE_NAME,
    RabbitMQSettings,
)
from shared.result import Result
from worker.brokers import (
    ConfirmedAioPikaBroker,
    application_broker,
    infrastructure_broker,
    server_verification_result_broker,
)


def _settings(**overrides: object) -> RabbitMQSettings:
    return RabbitMQSettings(amqp_url="amqp://unit:unit@localhost:5672/", **overrides)


def _delivery(*, headers: dict[str, object] | None = None, task_name: str | None = None):
    task = TaskiqMessage(
        task_id="result-operation-17",
        task_name=task_name or SERVER_VERIFY_RESULT_TOPIC,
        labels={},
        args=[],
        kwargs={
            "operation_id": "049dc8c2-f321-4ef7-9995-9f02311c813d",
            "generation": 2,
            "expected_server_version": 3,
            "outcome": "failed",
            "attempt": 1,
            "occurred_at": "2026-12-30T12:00:00+00:00",
            "error_code": "probe_failed",
            "observations": None,
        },
    )
    return SimpleNamespace(
        body=JSONSerializer().dumpb(task.model_dump(mode="json")),
        headers=headers or {"task_id": task.task_id, "task_name": task.task_name},
        message_id=task.task_id,
        correlation_id=None,
        content_type="application/json",
        ack=AsyncMock(),
        reject=AsyncMock(),
    )


class SuccessfulExecution:
    async def apply_server_verification_result(self, _message):
        return Result.ok(None)


def test_result_consumer_acknowledges_after_successful_durable_application() -> None:
    delivery = _delivery()
    publish_channel = SimpleNamespace(default_exchange=SimpleNamespace(publish=AsyncMock()))

    asyncio.run(
        consume_result_delivery(delivery, SuccessfulExecution(), publish_channel, _settings())
    )

    delivery.ack.assert_awaited_once_with()
    delivery.reject.assert_not_awaited()
    publish_channel.default_exchange.publish.assert_not_awaited()


def test_result_consumer_dead_letters_invalid_task_envelope() -> None:
    delivery = _delivery(task_name="server.verify.unexpected.v1")
    publish_channel = SimpleNamespace(default_exchange=SimpleNamespace(publish=AsyncMock()))

    asyncio.run(
        consume_result_delivery(delivery, SuccessfulExecution(), publish_channel, _settings())
    )

    delivery.reject.assert_awaited_once_with(requeue=False)
    delivery.ack.assert_not_awaited()
    publish_channel.default_exchange.publish.assert_not_awaited()


@pytest.mark.parametrize(
    "field,value",
    [
        ("operation_id", "not-a-uuid"),
        ("generation", True),
        ("attempt", -1),
        ("occurred_at", "2026-12-30T12:00:00"),
        ("outcome", "succeeded"),
        (
            "observations",
            {
                "address": "8.8.8.8",
                "operating_system": "Linux",
                "distribution": "debian",
                "os_version": "12",
                "architecture": "x86_64",
                "cpu_count": 2,
                "memory_bytes": 1024,
                "available_storage_bytes": 2048,
                "docker_version": None,
            },
        ),
    ],
)
def test_result_consumer_rejects_malformed_result_payloads(field, value) -> None:
    task = TaskiqMessage(
        task_id="result-operation-invalid",
        task_name=SERVER_VERIFY_RESULT_TOPIC,
        labels={},
        args=[],
        kwargs={
            "operation_id": "049dc8c2-f321-4ef7-9995-9f02311c813d",
            "generation": 2,
            "expected_server_version": 3,
            "outcome": "failed",
            "attempt": 1,
            "occurred_at": "2026-12-30T12:00:00+00:00",
            "error_code": "probe_failed",
            "observations": None,
        },
    )
    task.kwargs[field] = value
    body = JSONSerializer().dumpb(task.model_dump(mode="json"))

    with pytest.raises(InvalidResultDelivery):
        _result_message(body)


def test_temporary_backend_failure_is_republished_to_confirmed_delay_queue_before_ack() -> None:
    failure = HubApplicationError("platform_unavailable", "Unavailable", kind="unavailable")

    class UnavailableExecution:
        async def apply_server_verification_result(self, _message):
            return Result.fail(failure)

    delivery = _delivery(
        headers={"task_id": "result-operation-17", "task_name": SERVER_VERIFY_RESULT_TOPIC}
    )
    publish = AsyncMock()
    publish_channel = SimpleNamespace(default_exchange=SimpleNamespace(publish=publish))

    asyncio.run(
        consume_result_delivery(delivery, UnavailableExecution(), publish_channel, _settings())
    )

    publish.assert_awaited_once()
    assert publish.await_args.kwargs["routing_key"] == "server-verification-results.delay"
    assert publish.await_args.kwargs["mandatory"] is True
    retry_message = publish.await_args.args[0]
    assert retry_message.delivery_mode.value == 2
    assert retry_message.expiration == timedelta(seconds=5)
    assert retry_message.headers["ownlayer-result-retry-count"] == 1
    delivery.ack.assert_awaited_once_with()
    delivery.reject.assert_not_awaited()


def test_result_consumer_dead_letters_after_temporary_retry_limit() -> None:
    class UnavailableExecution:
        async def apply_server_verification_result(self, _message):
            raise RuntimeError("database temporarily unavailable")

    delivery = _delivery(
        headers={
            "task_id": "result-operation-17",
            "task_name": SERVER_VERIFY_RESULT_TOPIC,
            "ownlayer-result-retry-count": 5,
        }
    )
    publish_channel = SimpleNamespace(default_exchange=SimpleNamespace(publish=AsyncMock()))

    asyncio.run(
        consume_result_delivery(
            delivery,
            UnavailableExecution(),
            publish_channel,
            _settings(result_retry_limit=5),
        )
    )

    delivery.reject.assert_awaited_once_with(requeue=False)
    delivery.ack.assert_not_awaited()
    publish_channel.default_exchange.publish.assert_not_awaited()


def test_result_topology_has_isolated_durable_queues_and_dead_letter_routing() -> None:
    queues = [
        SimpleNamespace(bind=AsyncMock()),
        SimpleNamespace(bind=AsyncMock()),
        SimpleNamespace(bind=AsyncMock()),
    ]
    channel = SimpleNamespace(
        declare_exchange=AsyncMock(),
        declare_queue=AsyncMock(side_effect=queues),
    )

    asyncio.run(declare_result_topology(channel, _settings()))

    assert channel.declare_exchange.await_args.args == (TASK_EXCHANGE_NAME,)
    assert channel.declare_exchange.await_args.kwargs == {"type": "direct", "durable": True}
    assert channel.declare_queue.await_args_list[0].args == (DEAD_LETTER_QUEUE_NAME,)
    result_arguments = channel.declare_queue.await_args_list[1].kwargs["arguments"]
    assert result_arguments == {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": DEAD_LETTER_QUEUE_NAME,
        **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    }
    delay_arguments = channel.declare_queue.await_args_list[2].kwargs["arguments"]
    assert delay_arguments == {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": TASK_EXCHANGE_NAME,
        "x-dead-letter-routing-key": "server-verification-results",
        **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    }


def test_confirmed_taskiq_broker_uses_mandatory_confirmed_publisher_channel(monkeypatch) -> None:
    connection = SimpleNamespace(channel=AsyncMock(return_value=object()))
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr("worker.brokers.connect_robust", connect)
    broker = ConfirmedAioPikaBroker(url="amqp://unit:unit@localhost:5672/")
    monkeypatch.setattr(broker, "_declare_exchanges", AsyncMock())
    monkeypatch.setattr(broker, "_declare_queues", AsyncMock())

    asyncio.run(broker.startup())

    connection.channel.assert_awaited_once_with(
        publisher_confirms=True,
        on_return_raises=True,
    )


def test_taskiq_queues_configure_at_least_once_dead_lettering() -> None:
    for broker in (
        application_broker,
        infrastructure_broker,
        server_verification_result_broker,
    ):
        assert broker._task_queues[0].arguments == AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS
        assert broker._delay_queue is not None
        assert broker._delay_queue.arguments == AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS
