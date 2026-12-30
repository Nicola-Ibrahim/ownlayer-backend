"""RabbitMQ brokers for the independently configured execution pools."""

from aio_pika import ExchangeType, connect_robust
from taskiq import AsyncBroker
from taskiq.middlewares import SmartRetryMiddleware
from taskiq_aio_pika import AioPikaBroker, Exchange, Queue, QueueType

from shared.messaging.rabbitmq import (
    AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS,
    DEAD_LETTER_QUEUE_NAME,
    TASK_EXCHANGE_NAME,
    RabbitMQSettings,
)
from worker.settings import TaskiqSettings, WorkerRole

worker_settings = TaskiqSettings()
settings = RabbitMQSettings()  # type: ignore[call-arg]


class ConfirmedAioPikaBroker(AioPikaBroker):
    """Use publisher confirms and surface mandatory unroutable returns."""

    async def startup(self) -> None:
        await AsyncBroker.startup(self)
        self.write_conn = await connect_robust(
            self.url,
            loop=self._loop,
            **self._conn_kwargs,
        )
        self.write_channel = await self.write_conn.channel(
            publisher_confirms=True,
            on_return_raises=True,
        )
        if self.is_worker_process:
            self.read_conn = await connect_robust(
                self.url,
                loop=self._loop,
                **self._conn_kwargs,
            )
            self.read_channel = await self.read_conn.channel()
        await self._declare_exchanges()
        await self._declare_queues(self.write_channel)


def _create_broker(queue_name: str) -> ConfirmedAioPikaBroker:
    broker = ConfirmedAioPikaBroker(
        url=settings.amqp_url.get_secret_value(),
        qos=settings.prefetch_count,
        exchange=Exchange(name=TASK_EXCHANGE_NAME, type=ExchangeType.DIRECT),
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
    broker.with_middlewares(
        SmartRetryMiddleware(
            default_retry_count=worker_settings.retry_count,
            default_delay=worker_settings.retry_delay_seconds,
            use_jitter=True,
            use_delay_exponent=True,
            max_delay_exponent=worker_settings.retry_max_delay_seconds,
        )
    )
    return broker


application_broker = _create_broker(settings.queue_name)
infrastructure_broker = _create_broker(settings.infrastructure_queue_name)
server_verification_result_broker = _create_broker(settings.result_queue_name)


def broker_for_role(role: WorkerRole) -> ConfirmedAioPikaBroker:
    return infrastructure_broker if role is WorkerRole.PROVISIONING else application_broker
