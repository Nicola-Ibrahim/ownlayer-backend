"""RabbitMQ brokers for the independently configured execution pools."""

from shared.messaging.rabbitmq import (
    RESULT_DEAD_LETTER_QUEUE_NAME,
    RESULT_EXCHANGE_NAME,
    ConfirmedAioPikaBroker,
    RabbitMQSettings,
    make_task_broker,
)
from worker.settings import TaskiqSettings, WorkerRole

worker_settings = TaskiqSettings()
settings = RabbitMQSettings()


application_broker = make_task_broker(
    settings,
    settings.queue_name,
    retry_count=worker_settings.retry_count,
    retry_delay_seconds=worker_settings.retry_delay_seconds,
    retry_max_delay_seconds=worker_settings.retry_max_delay_seconds,
    worker_identity=True,
)
infrastructure_broker = make_task_broker(
    settings,
    settings.infrastructure_queue_name,
    retry_count=worker_settings.retry_count,
    retry_delay_seconds=worker_settings.retry_delay_seconds,
    retry_max_delay_seconds=worker_settings.retry_max_delay_seconds,
    provisioning_worker_identity=True,
)
server_verification_result_broker = make_task_broker(
    settings,
    settings.result_queue_name,
    retry_count=worker_settings.retry_count,
    retry_delay_seconds=worker_settings.retry_delay_seconds,
    retry_max_delay_seconds=worker_settings.retry_max_delay_seconds,
    exchange_name=RESULT_EXCHANGE_NAME,
    dead_letter_queue_name=RESULT_DEAD_LETTER_QUEUE_NAME,
    result_identity=True,
)


def broker_for_role(role: WorkerRole) -> ConfirmedAioPikaBroker:
    return infrastructure_broker if role is WorkerRole.PROVISIONING else application_broker
