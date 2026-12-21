"""Database connection settings, independent from API and backend behavior."""

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
        populate_by_name=True,
    )

    database_url: SecretStr = Field(validation_alias=AliasChoices("DATABASE_URL", "database_url"))
    database_connect_timeout: int = Field(ge=1, le=30, validation_alias="DATABASE_CONNECT_TIMEOUT")
    database_pool_size: int = Field(ge=1, le=100, validation_alias="DATABASE_POOL_SIZE")
    database_max_overflow: int = Field(ge=0, le=100, validation_alias="DATABASE_MAX_OVERFLOW")
    database_pool_timeout: int = Field(ge=1, le=300, validation_alias="DATABASE_POOL_TIMEOUT")
    database_pool_recycle_seconds: int = Field(
        ge=-1, le=86400, validation_alias="DATABASE_POOL_RECYCLE_SECONDS"
    )

    @field_validator("database_url")
    @classmethod
    def require_async_postgres_driver(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("Use a postgresql+psycopg connection URL")
        return value
