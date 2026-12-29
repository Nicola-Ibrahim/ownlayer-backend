"""Backend-owned consumer for durable server verification result messages."""

from datetime import datetime
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject, setup_dishka
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine
from taskiq import TaskiqEvents, TaskiqState
from taskiq_redis import RedisStreamBroker

from api.composition import make_api_container
from api.settings.config import get_api_settings
from backend_settings import BackendSettings
from hub.messages.infrastructure import (
    SERVER_VERIFY_RESULT_TOPIC,
    ServerVerificationObservations,
    ServerVerificationOutcome,
    ServerVerificationResultMessage,
)
from hub.server_verification_contracts import ServerVerificationExecution
from shared.db.settings import DatabaseSettings


class ResultConsumerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TASKIQ_", env_ignore_empty=True, frozen=True)
    redis_url: SecretStr
    result_queue_name: str = "server-verification-results"
    result_consumer_group: str = "backend-server-verification-results"
    max_connections: int = 20
    stream_max_length: int = 100_000


settings = ResultConsumerSettings()  # type: ignore[call-arg]
broker = RedisStreamBroker(
    url=settings.redis_url.get_secret_value(),
    queue_name=settings.result_queue_name,
    consumer_group_name=settings.result_consumer_group,
    max_connection_pool_size=settings.max_connections,
    maxlen=settings.stream_max_length,
    approximate=True,
)


@broker.task(task_name=SERVER_VERIFY_RESULT_TOPIC)
@inject(patch_module=True)
async def apply_server_verification_result(
    operation_id: str,
    generation: int,
    expected_server_version: int,
    outcome: str,
    attempt: int,
    occurred_at: str,
    execution: FromDishka[ServerVerificationExecution],
    error_code: str | None = None,
    observations: dict[str, object] | None = None,
) -> None:
    message = ServerVerificationResultMessage(
        operation_id=UUID(operation_id),
        generation=generation,
        expected_server_version=expected_server_version,
        outcome=ServerVerificationOutcome(outcome),
        attempt=attempt,
        occurred_at=datetime.fromisoformat(occurred_at),
        error_code=error_code,
        observations=(
            None
            if observations is None
            else ServerVerificationObservations.model_validate(observations)
        ),
    )
    result = await execution.apply_server_verification_result(message)
    if result.is_fail:
        raise RuntimeError("Backend could not durably apply server verification result")


backend = BackendSettings()  # type: ignore[call-arg]
api_settings = get_api_settings()
container = make_api_container(
    backend,
    DatabaseSettings(),  # type: ignore[call-arg]
    api_settings=api_settings,
    include_taskiq=True,
)
setup_dishka(container=container, broker=broker)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def start(_: TaskiqState) -> None:
    await container.get(AsyncEngine)


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def close(_: TaskiqState) -> None:
    await container.close()
