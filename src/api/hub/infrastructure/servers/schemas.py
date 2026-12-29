"""HTTP models for customer server registration and execution."""

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from hub.application.infrastructure.servers.register_server import CustomerVpsResult
from hub.application.infrastructure.servers.request_server_configuration import (
    ServerConfigurationResult,
)
from hub.application.infrastructure.servers.request_server_verification import (
    ServerVerificationResult,
)
from hub.application.interfaces.infrastructure import MAX_SSH_PRIVATE_KEY_LENGTH


class RegisterServerBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1, max_length=100)
    hostname: str = Field(min_length=1, max_length=253)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=32)
    host_key_fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")
    private_key: SecretStr = Field(max_length=MAX_SSH_PRIVATE_KEY_LENGTH, repr=False)


class ServerVerificationAcceptedView(ServerVerificationResult):
    status_url: str
    events_url: str


class ServerConfigurationAcceptedView(ServerConfigurationResult):
    status_url: str
    events_url: str


class CustomerVpsPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[CustomerVpsResult]
    next_cursor: str | None
