"""Private, typed entry point for independent server verification execution."""

from abc import ABC, abstractmethod
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_serializer

from hub.messages.infrastructure import ServerVerificationResultMessage
from shared.result import Result


class ServerVerificationContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    server_id: UUID
    organization_id: UUID
    expected_server_version: int
    hostname: str
    port: int
    username: str
    host_key_fingerprint: str
    private_key: SecretStr = Field(repr=False)

    @field_serializer("private_key")
    def serialize_private_key(self, value: SecretStr) -> str:
        return value.get_secret_value()


class ServerVerificationExecution(ABC):
    @abstractmethod
    async def get_server_verification_context(
        self, *, operation_id: UUID, generation: int, expected_server_version: int
    ) -> Result[ServerVerificationContext]: ...

    @abstractmethod
    async def apply_server_verification_result(
        self, message: ServerVerificationResultMessage
    ) -> Result[None]: ...
