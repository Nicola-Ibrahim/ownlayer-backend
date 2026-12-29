"""Redis Streams brokers for the independently configured execution pools."""

from taskiq.abc.schedule_source import ScheduleSource
from taskiq.middlewares import SmartRetryMiddleware
from taskiq_redis import ListRedisScheduleSource, RedisStreamBroker

from worker.settings import TaskiqSettings, WorkerRole

settings = TaskiqSettings()  # type: ignore[call-arg]

application_retry_schedule_source = ListRedisScheduleSource(
    url=settings.redis_url.get_secret_value()
)


def _create_broker(
    *,
    queue_name: str,
    consumer_group: str,
    schedule_source: ScheduleSource | None = None,
) -> RedisStreamBroker:
    broker = RedisStreamBroker(
        url=settings.redis_url.get_secret_value(),
        queue_name=queue_name,
        consumer_group_name=consumer_group,
        max_connection_pool_size=settings.max_connections,
        maxlen=settings.stream_max_length,
        approximate=True,
        idle_timeout=settings.idle_timeout_ms,
        unacknowledged_lock_timeout=settings.reclaim_lock_timeout_seconds,
    )
    retry = SmartRetryMiddleware(
        default_retry_count=settings.retry_count,
        default_delay=settings.retry_delay_seconds,
        use_jitter=True,
        use_delay_exponent=True,
        max_delay_exponent=settings.retry_max_delay_seconds,
        schedule_source=schedule_source,
    )
    return broker.with_middlewares(retry)


application_broker = _create_broker(
    queue_name=settings.queue_name,
    consumer_group=settings.consumer_group,
    schedule_source=application_retry_schedule_source,
)

infrastructure_broker = _create_broker(
    queue_name=f"{settings.queue_name}-infrastructure",
    consumer_group=f"{settings.consumer_group}-infrastructure",
)

server_verification_result_broker = _create_broker(
    queue_name=settings.result_queue_name,
    consumer_group=settings.result_consumer_group,
)


def broker_for_role(role: WorkerRole) -> RedisStreamBroker:
    return infrastructure_broker if role is WorkerRole.PROVISIONING else application_broker
