"""Runtime polling settings shared by independently owned outbox relays."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OutboxRelaySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TASKIQ_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    outbox_batch_size: int = Field(default=100, ge=1, le=1000)
    outbox_lease_seconds: int = Field(default=60, ge=1, le=3600)
    outbox_retry_delay_seconds: int = Field(default=5, ge=1, le=3600)
    outbox_poll_interval_seconds: float = Field(default=1, gt=0, le=60)
