"""Isolated Redis stream for infrastructure execution subscribers."""

from taskiq.middlewares import SmartRetryMiddleware
from taskiq_redis import RedisStreamBroker

from worker.settings import TaskiqSettings

settings = TaskiqSettings()  # type: ignore[call-arg]

broker = RedisStreamBroker(
    url=settings.redis_url.get_secret_value(),
    queue_name=f"{settings.queue_name}-infrastructure",
    consumer_group_name=f"{settings.consumer_group}-infrastructure",
    max_connection_pool_size=settings.max_connections,
    maxlen=settings.stream_max_length,
    approximate=True,
    idle_timeout=settings.idle_timeout_ms,
    unacknowledged_lock_timeout=settings.reclaim_lock_timeout_seconds,
).with_middlewares(
    SmartRetryMiddleware(
        default_retry_count=settings.retry_count,
        default_delay=settings.retry_delay_seconds,
        use_jitter=True,
        use_delay_exponent=True,
        max_delay_exponent=settings.retry_max_delay_seconds,
    )
)
