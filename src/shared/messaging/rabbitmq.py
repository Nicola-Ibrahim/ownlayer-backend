"""Shared RabbitMQ topology and connection settings."""

from typing import Any

from aio_pika import ExchangeType, connect_robust
from aio_pika.abc import AbstractChannel, AbstractQueue
from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from taskiq import AsyncBroker
from taskiq.middlewares import SmartRetryMiddleware
from taskiq_aio_pika import AioPikaBroker, Exchange, Queue, QueueType

TASK_EXCHANGE_NAME = "ownlayer.tasks"
DEAD_LETTER_QUEUE_NAME = "ownlayer.tasks.dead-letter"
RESULT_EXCHANGE_NAME = "ownlayer.results"
# Keep the persisted result dead-letter target until its controlled queue cutover.
RESULT_DEAD_LETTER_QUEUE_NAME = DEAD_LETTER_QUEUE_NAME
INFRASTRUCTURE_QUEUE_SUFFIX = "-infrastructure"
RESULT_QUEUE_NAME = "server-verification-results"
AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS = {
    "x-dead-letter-strategy": "at-least-once",
    "x-overflow": "reject-publish",
}


class ConfirmedAioPikaBroker(AioPikaBroker):
    """Use publisher confirms and surface mandatory unroutable returns."""

    async def startup(self) -> None:
        await AsyncBroker.startup(self)
        self.write_conn = await connect_robust(self.url, loop=self._loop, **self._conn_kwargs)
        self.write_channel = await self.write_conn.channel(
            publisher_confirms=True,
            on_return_raises=True,
        )
        if self.is_worker_process:
            self.read_conn = await connect_robust(self.url, loop=self._loop, **self._conn_kwargs)
            self.read_channel = await self.read_conn.channel()
        await self._declare_exchanges()
        await self._declare_queues(self.write_channel)


def task_queue_name(queue_name: str, *, delay: bool = False) -> str:
    return f"{queue_name}.delay" if delay else queue_name


def task_queue_arguments(dead_letter_queue_name: str) -> dict[str, Any]:
    return {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": dead_letter_queue_name,
        **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    }


def delayed_queue_arguments(queue_name: str, exchange_name: str) -> dict[str, Any]:
    return {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": exchange_name,
        "x-dead-letter-routing-key": queue_name,
        **AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    }


def make_task_broker(
    settings: RabbitMQSettings,
    queue_name: str,
    *,
    retry_count: int,
    retry_delay_seconds: int,
    retry_max_delay_seconds: int,
    exchange_name: str = TASK_EXCHANGE_NAME,
    dead_letter_queue_name: str = DEAD_LETTER_QUEUE_NAME,
    result_identity: bool = False,
    worker_identity: bool = False,
    provisioning_worker_identity: bool = False,
    include_delay_queue: bool = True,
) -> ConfirmedAioPikaBroker:
    broker = ConfirmedAioPikaBroker(
        url=(
            settings.trusted_result_amqp_url
            if result_identity
            else settings.provisioning_worker_url
            if provisioning_worker_identity
            else settings.command_worker_amqp_url
            if worker_identity
            else settings.command_amqp_url
        ).get_secret_value(),
        qos=settings.prefetch_count,
        exchange=Exchange(name=exchange_name, type=ExchangeType.DIRECT),
        task_queues=[
            Queue(
                name=queue_name,
                routing_key=queue_name,
                type=QueueType.QUORUM,
                arguments=task_queue_arguments(dead_letter_queue_name),
            )
        ],
        dead_letter_queue=Queue(
            name=dead_letter_queue_name,
            routing_key=dead_letter_queue_name,
            type=QueueType.QUORUM,
        ),
        delay_queue=(
            Queue(
                name=task_queue_name(queue_name, delay=True),
                type=QueueType.QUORUM,
                arguments=delayed_queue_arguments(queue_name, exchange_name),
            )
            if include_delay_queue
            else None
        ),
    )
    broker.with_middlewares(
        SmartRetryMiddleware(
            default_retry_count=retry_count,
            default_delay=retry_delay_seconds,
            use_jitter=True,
            use_delay_exponent=True,
            max_delay_exponent=retry_max_delay_seconds,
        )
    )
    return broker


class RabbitMQSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TASKIQ_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
        populate_by_name=True,
    )

    amqp_url: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "TASKIQ_COMMAND_AMQP_URL",
            "TASKIQ_AMQP_URL",
            "amqp_url",
        ),
    )
    worker_amqp_url: SecretStr | None = Field(default=None, repr=False)
    provisioning_worker_amqp_url: SecretStr | None = Field(default=None, repr=False)
    result_amqp_url: SecretStr | None = Field(default=None, repr=False)
    result_consumer_amqp_url: SecretStr | None = Field(default=None, repr=False)
    queue_name: str = Field(default="devops-hub:tasks", min_length=1, max_length=128)
    result_queue_name: str = Field(default=RESULT_QUEUE_NAME, min_length=1, max_length=128)
    prefetch_count: int = Field(default=10, ge=1, le=1000)
    result_retry_limit: int = Field(default=5, ge=1, le=20)
    result_retry_delay_seconds: int = Field(default=5, ge=1, le=3600)

    @model_validator(mode="after")
    def require_a_broker_identity(self) -> RabbitMQSettings:
        if not any(
            (
                self.amqp_url,
                self.worker_amqp_url,
                self.provisioning_worker_amqp_url,
                self.result_amqp_url,
                self.result_consumer_amqp_url,
            )
        ):
            raise ValueError("At least one TASKIQ_*_AMQP_URL setting is required")
        return self

    @property
    def infrastructure_queue_name(self) -> str:
        return f"{self.queue_name}{INFRASTRUCTURE_QUEUE_SUFFIX}"

    @property
    def command_amqp_url(self) -> SecretStr:
        """Command broker identity, preferring the split setting during migration."""
        for identity in (
            self.amqp_url,
            self.worker_amqp_url,
            self.provisioning_worker_amqp_url,
            self.result_amqp_url,
            self.result_consumer_amqp_url,
        ):
            if identity is not None:
                return identity
        raise RuntimeError("No RabbitMQ identity is configured")

    @property
    def trusted_result_amqp_url(self) -> SecretStr:
        """Trusted result identity, falling back only for legacy local deployments."""
        return self.result_amqp_url or self.command_amqp_url

    @property
    def command_worker_amqp_url(self) -> SecretStr:
        return self.worker_amqp_url or self.command_amqp_url

    @property
    def provisioning_worker_url(self) -> SecretStr:
        return self.provisioning_worker_amqp_url or self.command_worker_amqp_url

    @property
    def result_consumer_url(self) -> SecretStr:
        return self.result_consumer_amqp_url or self.trusted_result_amqp_url


async def declare_result_topology(
    channel: AbstractChannel,
    settings: RabbitMQSettings,
) -> tuple[AbstractQueue, AbstractQueue]:
    """Declare result routes while retaining persisted queue arguments during cutover."""
    await channel.declare_exchange(
        RESULT_EXCHANGE_NAME,
        type=ExchangeType.DIRECT,
        durable=True,
    )
    await channel.declare_queue(
        RESULT_DEAD_LETTER_QUEUE_NAME,
        durable=True,
        arguments={"x-queue-type": "quorum"},
    )
    result_queue = await channel.declare_queue(
        settings.result_queue_name,
        durable=True,
        arguments={
            **task_queue_arguments(RESULT_DEAD_LETTER_QUEUE_NAME),
        },
    )
    # The result publisher owns exchange-to-queue binding. This consumer identity
    # must not receive exchange write permission just to install bindings.
    delay_queue_name = task_queue_name(settings.result_queue_name, delay=True)
    delay_queue = await channel.declare_queue(
        delay_queue_name,
        durable=True,
        arguments={
            **delayed_queue_arguments(settings.result_queue_name, RESULT_EXCHANGE_NAME),
        },
    )
    return result_queue, delay_queue
