"""Validated API settings and HTTP-only browser cookie policy."""

from dataclasses import dataclass
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_ALLOWED_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000")


class APISettings(BaseSettings):
    """HTTP metadata and OpenAPI endpoints, loaded from ``API_*`` environment values.

    Dotenv loading is intentionally disabled: runtime configuration comes from the
    process environment or an explicitly injected settings instance.
    """

    model_config = SettingsConfigDict(
        env_prefix="API_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
        populate_by_name=True,
    )

    title: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=32)
    description: str = Field(max_length=2000)
    openapi_url: str | None
    docs_url: str | None
    redoc_url: str | None
    allowed_origins: tuple[str, ...]
    trusted_hosts: tuple[str, ...]
    cookie_secure: bool
    environment: Literal["local", "test", "server"] = "local"
    frontend_origin: str = "http://localhost:3000"
    metrics_token: SecretStr | None = None

    @field_validator("allowed_origins")
    @classmethod
    def validate_allowed_origins(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(origin.rstrip("/") for origin in value)
        if any(not _is_http_origin(origin) for origin in normalized):
            raise ValueError("Allowed origins must be absolute HTTP(S) origins without paths")
        return normalized

    @field_validator("trusted_hosts")
    @classmethod
    def validate_trusted_hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not host or "/" in host or " " in host for host in value):
            raise ValueError("Trusted hosts must be host names or supported wildcard patterns")
        return value

    @field_validator("frontend_origin")
    @classmethod
    def validate_frontend_origin(cls, value: str) -> str:
        if not _is_http_origin(value.rstrip("/")):
            raise ValueError("Frontend origin must be an absolute HTTP(S) origin")
        return value.rstrip("/")

    @model_validator(mode="after")
    def secure_cookie_origins(self) -> APISettings:
        if self.environment == "server" and not self.cookie_secure:
            raise ValueError("Production browser sessions require secure cookies")
        if self.environment == "server" and (
            not self.frontend_origin.startswith("https://")
            or any(not origin.startswith("https://") for origin in self.allowed_origins)
        ):
            raise ValueError("Secure browser sessions require HTTPS frontend and allowed origins")
        return self


def _is_http_origin(value: str) -> bool:
    try:
        origin = urlsplit(value)
        return (
            origin.scheme in {"http", "https"}
            and bool(origin.hostname)
            and origin.username is None
            and origin.password is None
            and not origin.path
            and not origin.query
            and not origin.fragment
            and "*" not in origin.netloc
        )
    except ValueError:
        return False


@lru_cache(maxsize=1)
def get_api_settings() -> APISettings:
    """Load API settings once per process; tests can clear this cache explicitly."""
    return APISettings()  # type: ignore[call-arg]


@dataclass(frozen=True, slots=True)
class BrowserCookiePolicy:
    secure: bool
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS
