"""RabbitMQ brokers for the independently configured execution pools."""

from typing import cast

from shared.messaging.rabbitmq import (
    ConfirmedAioPikaBroker,
    RabbitMQSettings,
    make_task_broker,
)
from worker.settings import TaskiqSettings, WorkerRole

worker_settings = TaskiqSettings()
settings = RabbitMQSettings()
application_broker = cast(
    ConfirmedAioPikaBroker,
    (
        make_task_broker(
            settings.worker_amqp_url,
            settings.queue_name,
            retry_count=worker_settings.retry_count,
            retry_delay_seconds=worker_settings.retry_delay_seconds,
            retry_max_delay_seconds=worker_settings.retry_max_delay_seconds,
            prefetch_count=settings.prefetch_count,
        )
        if settings.worker_amqp_url is not None
        else None
    ),
)
infrastructure_broker = cast(
    ConfirmedAioPikaBroker,
    (
        make_task_broker(
            settings.provisioning_worker_amqp_url,
            settings.infrastructure_queue_name,
            retry_count=worker_settings.retry_count,
            retry_delay_seconds=worker_settings.retry_delay_seconds,
            retry_max_delay_seconds=worker_settings.retry_max_delay_seconds,
            prefetch_count=settings.prefetch_count,
        )
        if settings.provisioning_worker_amqp_url is not None
        else None
    ),
)


def broker_for_role(role: WorkerRole) -> ConfirmedAioPikaBroker:
    broker = infrastructure_broker if role is WorkerRole.PROVISIONING else application_broker
    if broker is None:
        setting = (
            "TASKIQ_PROVISIONING_WORKER_AMQP_URL"
            if role is WorkerRole.PROVISIONING
            else "TASKIQ_WORKER_AMQP_URL"
        )
        raise RuntimeError(f"{setting} is required for the selected Worker role")
    return broker
