"""RabbitMQ publication and Backend result acknowledgement contracts."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from taskiq import TaskiqMessage
from taskiq.serializers import JSONSerializer

from api.command_relay import TaskiqCommandPublisher
from api.result_consumer import (
    InvalidResultDelivery,
    _result_message,
    apply_server_verification_result,
    consume_result_delivery,
    declare_result_topology,
)
from backend_core.result import Result
from hub.application.shared.errors import HubApplicationError
from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_RESULT_TOPIC,
    IMAGE_BUILD_RESULT_TOPIC,
    PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
    DeploymentExecutionResultMessage,
    ImageBuildExecutionResultMessage,
    ProductionDeploymentCompletedResultMessage,
)
from ownlayer_contracts.hosting import (
    HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
    HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
    HostingConfigurationPublicationResultMessage,
    HostingExecutionResultMessage,
)
from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_RESULT_TOPIC,
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_RESULT_TOPIC,
    TERRAFORM_RESULT_TOPIC,
    ServerConfigurationResultMessage,
    TerraformExecutionResultMessage,
)
from ownlayer_contracts.resources import RESOURCE_OPERATION_TOPIC
from ownlayer_contracts.source_control import (
    PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC,
    SOURCE_IMPORT_RESULT_TOPIC,
    SOURCE_PREPARATION_RESULT_TOPIC,
    PrivateRepositoryCreationResultMessage,
    SourceImportResultMessage,
    SourcePreparationResultMessage,
)
from shared.messaging import rabbitmq_permissions
from shared.messaging.rabbitmq import (
    AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    DEAD_LETTER_QUEUE_NAME,
    RESULT_DEAD_LETTER_QUEUE_NAME,
    RESULT_EXCHANGE_NAME,
    RESULT_QUEUE_NAME,
    RabbitMQSettings,
    make_task_broker,
)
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


@pytest.mark.parametrize(
    ("message", "task_name", "method"),
    [
        (
            ServerConfigurationResultMessage(
                operation_id=uuid4(),
                generation=3,
                expected_server_version=8,
                attempt=1,
                outcome="succeeded",
                occurred_at=datetime.now(UTC),
            ),
            SERVER_CONFIGURE_RESULT_TOPIC,
            "apply_server_configuration_result",
        ),
        (
            TerraformExecutionResultMessage(
                run_id=uuid4(),
                generation=4,
                stage="plan",
                stack_revision=2,
                stack_version=7,
                connection_version=9,
                attempt=1,
                outcome="failed",
                error_code="provider_unavailable",
                occurred_at=datetime.now(UTC),
            ),
            TERRAFORM_RESULT_TOPIC,
            "apply_terraform_execution_result",
        ),
    ],
)
def test_result_consumer_dispatches_configuration_and_terraform_contracts(
    message, task_name, method
) -> None:
    task = TaskiqMessage(
        task_id=str(uuid4()),
        task_name=task_name,
        labels={},
        args=[],
        kwargs=message.model_dump(mode="json"),
    )
    delivery = SimpleNamespace(
        body=JSONSerializer().dumpb(task.model_dump(mode="json")),
        headers={"task_id": task.task_id, "task_name": task.task_name},
        message_id=task.task_id,
        correlation_id=None,
        content_type="application/json",
        ack=AsyncMock(),
        reject=AsyncMock(),
    )

    class Execution:
        applied = None

        async def apply_server_verification_result(self, value):
            self.applied = value
            return Result.ok(None)

        async def apply_server_configuration_result(self, value):
            self.applied = value
            return Result.ok(None)

        async def apply_terraform_execution_result(self, value):
            self.applied = value
            return Result.ok(None)

    execution = Execution()
    publish_channel = SimpleNamespace(default_exchange=SimpleNamespace(publish=AsyncMock()))

    asyncio.run(consume_result_delivery(delivery, execution, publish_channel, _settings()))

    assert execution.applied == message
    delivery.ack.assert_awaited_once_with()
    delivery.reject.assert_not_awaited()


@pytest.mark.parametrize(
    ("message", "task_name", "method"),
    [
        (
            PrivateRepositoryCreationResultMessage(
                creation_id=uuid4(),
                outcome="succeeded",
                occurred_at=datetime.now(UTC),
                provider_repository_id="123",
                slug="owner/repository",
                web_url="https://github.com/owner/repository",
                default_branch="main",
            ),
            PRIVATE_REPOSITORY_CREATION_RESULT_TOPIC,
            "apply_private_repository_creation_result",
        ),
        (
            SourceImportResultMessage(
                import_id=uuid4(),
                outcome="failed",
                occurred_at=datetime.now(UTC),
                error_code="provider_failure",
            ),
            SOURCE_IMPORT_RESULT_TOPIC,
            "apply_source_import_result",
        ),
        (
            SourcePreparationResultMessage(
                preparation_id=uuid4(),
                project_id=uuid4(),
                generation=2,
                outcome="failed",
                occurred_at=datetime.now(UTC),
                error_code="provider_failure",
                retryable=True,
            ),
            SOURCE_PREPARATION_RESULT_TOPIC,
            "apply_source_preparation_result",
        ),
        (
            HostingConfigurationPublicationResultMessage(
                project_id=uuid4(),
                revision=2,
                outcome="failed",
                occurred_at=datetime.now(UTC),
                error_code="provider_failure",
            ),
            HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
            "apply_hosting_configuration_publication_result",
        ),
        (
            HostingExecutionResultMessage(
                project_id=uuid4(),
                revision=3,
                outcome="succeeded",
                occurred_at=datetime.now(UTC),
            ),
            HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
            "apply_hosting_delivery_configuration_result",
        ),
        (
            HostingExecutionResultMessage(
                project_id=uuid4(),
                revision=4,
                outcome="failed",
                occurred_at=datetime.now(UTC),
                error_code="provider_failure",
            ),
            HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
            "apply_hosting_delivery_disconnection_result",
        ),
        (
            ProductionDeploymentCompletedResultMessage(
                project_id=uuid4(),
                deployment_id=uuid4(),
                environment_id=uuid4(),
                generation=3,
                completed_at=datetime.now(UTC),
            ),
            PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
            "apply_production_deployment_completed_result",
        ),
    ],
)
def test_result_consumer_dispatches_source_and_hosting_contracts(
    message, task_name, method
) -> None:
    task = TaskiqMessage(
        task_id=str(uuid4()),
        task_name=task_name,
        labels={},
        args=[],
        kwargs=message.model_dump(mode="json"),
    )
    parsed_task, parsed_message = _result_message(
        JSONSerializer().dumpb(task.model_dump(mode="json"))
    )
    applied: list[object] = []

    async def apply(value):
        applied.append(value)
        return Result.ok(None)

    execution = SimpleNamespace(**{method: apply})
    asyncio.run(apply_server_verification_result(parsed_task, parsed_message, execution))

    assert applied == [message]


def test_result_consumer_parses_and_dispatches_image_build_result() -> None:
    result = ImageBuildExecutionResultMessage(
        build_id=uuid4(),
        project_id=uuid4(),
        generation=3,
        expected_version=8,
        attempt=2,
        outcome="failed",
        started_at=datetime(2026, 12, 30, 12, tzinfo=UTC),
        completed_at=datetime(2026, 12, 30, 12, 1, tzinfo=UTC),
        failure_code="builder_unavailable",
    )
    task = TaskiqMessage(
        task_id=str(uuid4()),
        task_name=IMAGE_BUILD_RESULT_TOPIC,
        labels={},
        args=[],
        kwargs={"result": result.model_dump_json()},
    )
    parsed_task, parsed_result = _result_message(
        JSONSerializer().dumpb(task.model_dump(mode="json"))
    )
    applied: list[ImageBuildExecutionResultMessage] = []

    async def apply(message: ImageBuildExecutionResultMessage):
        applied.append(message)
        return Result.ok(None)

    execution = SimpleNamespace(apply_image_build_execution_result=apply)
    asyncio.run(apply_server_verification_result(parsed_task, parsed_result, execution))

    assert applied == [result]


def test_result_consumer_parses_and_dispatches_deployment_result() -> None:
    result = DeploymentExecutionResultMessage(
        deployment_id=uuid4(),
        project_id=uuid4(),
        environment_id=uuid4(),
        generation=2,
        expected_version=7,
        attempt=1,
        operation="verifying",
        outcome="succeeded",
        started_at=datetime(2026, 12, 30, 12, tzinfo=UTC),
        completed_at=datetime(2026, 12, 30, 12, 1, tzinfo=UTC),
        healthy=True,
    )
    task = TaskiqMessage(
        task_id=str(uuid4()),
        task_name=APPLICATION_DEPLOY_RESULT_TOPIC,
        labels={},
        args=[],
        kwargs={"result": result.model_dump_json()},
    )
    parsed_task, parsed_result = _result_message(
        JSONSerializer().dumpb(task.model_dump(mode="json"))
    )
    applied: list[DeploymentExecutionResultMessage] = []

    async def apply(message: DeploymentExecutionResultMessage):
        applied.append(message)
        return Result.ok(None)

    execution = SimpleNamespace(apply_deployment_execution_result=apply)
    asyncio.run(apply_server_verification_result(parsed_task, parsed_result, execution))

    assert applied == [result]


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


def test_result_topology_uses_durable_retry_routes_and_preserves_dead_lettering() -> None:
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

    assert [call.args[0] for call in channel.declare_exchange.await_args_list] == [
        RESULT_EXCHANGE_NAME,
    ]
    assert all(
        call.kwargs == {"type": "direct", "durable": True}
        for call in channel.declare_exchange.await_args_list
    )
    assert not any(queue.bind.await_count for queue in queues)
    assert channel.declare_queue.await_args_list[0].args == (RESULT_DEAD_LETTER_QUEUE_NAME,)
    result_arguments = channel.declare_queue.await_args_list[1].kwargs["arguments"]
    assert result_arguments == {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": RESULT_DEAD_LETTER_QUEUE_NAME,
        **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    }
    delay_arguments = channel.declare_queue.await_args_list[2].kwargs["arguments"]
    assert delay_arguments == {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": RESULT_EXCHANGE_NAME,
        "x-dead-letter-routing-key": RESULT_QUEUE_NAME,
        **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    }


def test_confirmed_taskiq_broker_uses_mandatory_confirmed_publisher_channel(monkeypatch) -> None:
    connection = SimpleNamespace(channel=AsyncMock(return_value=object()))
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr("shared.messaging.rabbitmq.connect_robust", connect)
    broker = ConfirmedAioPikaBroker(url="amqp://unit:unit@localhost:5672/")
    monkeypatch.setattr(broker, "_declare_exchanges", AsyncMock())
    monkeypatch.setattr(broker, "_declare_queues", AsyncMock())

    asyncio.run(broker.startup())

    connection.channel.assert_awaited_once_with(
        publisher_confirms=True,
        on_return_raises=True,
    )


def test_taskiq_queues_configure_at_least_once_dead_lettering() -> None:
    for broker in (application_broker, infrastructure_broker, server_verification_result_broker):
        task_queue = broker._task_queues[0]
        assert task_queue.arguments == {
            "x-queue-type": "quorum",
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": DEAD_LETTER_QUEUE_NAME,
            **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
        }
        assert broker._delay_queue is not None
        assert broker._delay_queue.arguments == {
            "x-queue-type": "quorum",
            "x-dead-letter-exchange": broker._exchange.name,
            "x-dead-letter-routing-key": task_queue.name,
            **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
        }


def test_command_worker_and_trusted_result_brokers_use_distinct_identities() -> None:
    settings = RabbitMQSettings(
        amqp_url="amqp://command-publisher:secret@localhost/",
        worker_amqp_url="amqp://command-worker:secret@localhost/",
        provisioning_worker_amqp_url="amqp://provisioning-worker:secret@localhost/",
        result_amqp_url="amqp://result-publisher:secret@localhost/",
        result_consumer_amqp_url="amqp://result-consumer:secret@localhost/",
    )
    values = {
        "retry_count": 1,
        "retry_delay_seconds": 1,
        "retry_max_delay_seconds": 10,
    }

    assert make_task_broker(settings, settings.queue_name, **values).url.endswith(
        "command-publisher:secret@localhost/"
    )
    assert make_task_broker(
        settings, settings.queue_name, worker_identity=True, **values
    ).url.endswith("command-worker:secret@localhost/")
    assert make_task_broker(
        settings, settings.infrastructure_queue_name, provisioning_worker_identity=True, **values
    ).url.endswith("provisioning-worker:secret@localhost/")
    assert make_task_broker(
        settings, settings.result_queue_name, result_identity=True, **values
    ).url.endswith("result-publisher:secret@localhost/")
    assert settings.result_consumer_url.get_secret_value().endswith(
        "result-consumer:secret@localhost/"
    )


def test_command_broker_accepts_the_role_specific_environment_name(monkeypatch) -> None:
    monkeypatch.setenv("TASKIQ_COMMAND_AMQP_URL", "amqp://command-publisher:secret@localhost/")
    assert (
        RabbitMQSettings().command_amqp_url.get_secret_value()
        == "amqp://command-publisher:secret@localhost/"
    )


def test_rabbitmq_permissions_are_scoped_to_distinct_runtime_identities(monkeypatch) -> None:
    monkeypatch.setenv("RABBITMQ_DEFAULT_USER", "administrator")
    monkeypatch.setenv("TASKIQ_QUEUE_NAME", "ownlayer:unit")
    monkeypatch.setenv("TASKIQ_RESULT_QUEUE_NAME", "unit-results")
    for env_name, user in (
        ("TASKIQ_COMMAND_AMQP_URL", "command-publisher"),
        ("TASKIQ_WORKER_AMQP_URL", "command-worker"),
        ("TASKIQ_PROVISIONING_WORKER_AMQP_URL", "provisioning-worker"),
        ("TASKIQ_RESULT_AMQP_URL", "result-publisher"),
        ("TASKIQ_RESULT_CONSUMER_AMQP_URL", "result-consumer"),
    ):
        monkeypatch.setenv(env_name, f"amqp://{user}:secret@localhost:5672/%2f")

    installed: dict[str, dict[str, str]] = {}

    def install_user(username, _password, *, configure, write, read):
        installed[username] = {
            "configure": configure,
            "write": write,
            "read": read,
        }

    monkeypatch.setattr(rabbitmq_permissions, "_install_user", install_user)
    rabbitmq_permissions.install_permissions()

    assert set(installed) == {
        "command-publisher",
        "command-worker",
        "provisioning-worker",
        "result-publisher",
        "result-consumer",
    }
    assert re.fullmatch(installed["command-publisher"]["write"], "ownlayer.tasks")
    assert re.fullmatch(installed["command-publisher"]["write"], "ownlayer:unit")
    assert re.fullmatch(installed["command-publisher"]["read"], "ownlayer.tasks")
    assert not re.fullmatch(installed["command-publisher"]["read"], "ownlayer.results")
    assert re.fullmatch(installed["command-worker"]["read"], "ownlayer:unit")
    assert re.fullmatch(installed["command-worker"]["read"], "ownlayer:unit.delay")
    assert re.fullmatch(installed["command-worker"]["read"], "ownlayer.tasks")
    assert re.fullmatch(installed["command-worker"]["write"], "ownlayer:unit")
    assert not re.fullmatch(installed["command-worker"]["read"], "ownlayer:unit-infrastructure")
    assert re.fullmatch(installed["provisioning-worker"]["read"], "ownlayer:unit-infrastructure")
    assert re.fullmatch(
        installed["provisioning-worker"]["read"], "ownlayer:unit-infrastructure.delay"
    )
    assert re.fullmatch(installed["provisioning-worker"]["read"], "ownlayer.tasks")
    assert re.fullmatch(installed["result-publisher"]["write"], "ownlayer.results")
    assert re.fullmatch(installed["result-publisher"]["write"], "unit-results")
    assert re.fullmatch(installed["result-publisher"]["read"], "ownlayer.results")
    assert re.fullmatch(installed["result-publisher"]["read"], "unit-results.delay")
    assert re.fullmatch(installed["result-consumer"]["read"], "unit-results")
    assert re.fullmatch(installed["result-consumer"]["read"], "unit-results.delay")
    assert not re.fullmatch(installed["result-consumer"]["read"], "ownlayer:unit")
    assert not re.fullmatch(installed["result-consumer"]["write"], "ownlayer.results")
    assert not re.fullmatch(installed["result-consumer"]["write"], "ownlayer.tasks")
    assert not re.fullmatch(installed["result-consumer"]["configure"], "ownlayer.tasks")


def test_backend_command_publisher_routes_taskiq_messages_without_worker_registry(
    monkeypatch,
) -> None:
    calls: list[tuple[str, object, str, dict[str, object]]] = []

    class Kicker:
        def __init__(self, topic, broker, labels):
            self.topic = topic
            self.broker = broker
            self.task_id = ""
            assert labels == {}

        def with_task_id(self, task_id):
            self.task_id = task_id
            return self

        async def kiq(self, **payload):
            calls.append((self.topic, self.broker, self.task_id, payload))

    monkeypatch.setattr("api.command_relay.AsyncKicker", Kicker)
    application_broker = object()
    infrastructure_broker = object()
    publisher = TaskiqCommandPublisher(application_broker, infrastructure_broker)
    message_id = uuid4()

    async def publish() -> None:
        await publisher.publish(
            RESOURCE_OPERATION_TOPIC, {"operation_id": "resource-1"}, message_id
        )
        await publisher.publish(SERVER_CONFIGURE_TOPIC, {"server_id": "server-1"}, message_id)

    asyncio.run(publish())

    assert calls == [
        (
            RESOURCE_OPERATION_TOPIC,
            application_broker,
            str(message_id),
            {"operation_id": "resource-1"},
        ),
        (SERVER_CONFIGURE_TOPIC, infrastructure_broker, str(message_id), {"server_id": "server-1"}),
    ]
    with pytest.raises(ValueError, match="trusted result"):
        asyncio.run(publisher.publish(SERVER_VERIFY_RESULT_TOPIC, {}, message_id))
    with pytest.raises(ValueError, match="Unsupported Backend command topic"):
        asyncio.run(publisher.publish("unregistered.v1", {}, message_id))
