"""Shared RabbitMQ topology and connection settings."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

TASK_EXCHANGE_NAME = "ownlayer.tasks"
DEAD_LETTER_QUEUE_NAME = "ownlayer.tasks.dead-letter"
INFRASTRUCTURE_QUEUE_SUFFIX = "-infrastructure"
RESULT_QUEUE_NAME = "server-verification-results"
AT_LEAST_ONCE_DEAD_LETTER_ARGUMENTS = {
    "x-dead-letter-strategy": "at-least-once",
    "x-overflow": "reject-publish",
}


class RabbitMQSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TASKIQ_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    amqp_url: SecretStr = Field(repr=False)
    queue_name: str = Field(default="devops-hub:tasks", min_length=1, max_length=128)
    result_queue_name: str = Field(default=RESULT_QUEUE_NAME, min_length=1, max_length=128)
    prefetch_count: int = Field(default=10, ge=1, le=1000)
    result_retry_limit: int = Field(default=5, ge=1, le=20)
    result_retry_delay_seconds: int = Field(default=5, ge=1, le=3600)

    @property
    def infrastructure_queue_name(self) -> str:
        return f"{self.queue_name}{INFRASTRUCTURE_QUEUE_SUFFIX}"
