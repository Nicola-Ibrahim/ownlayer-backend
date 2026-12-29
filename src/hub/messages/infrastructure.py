"""Versioned resource and customer infrastructure execution messages."""

import ipaddress
import re
from datetime import datetime
from enum import StrEnum
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_serializer,
    field_validator,
    model_validator,
)

from hub.messages import ExecutionMessage


class ServerVerificationOutcome(StrEnum):
    RUNNING = "running"
    RETRY_SCHEDULED = "retry_scheduled"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ServerVerificationObservations(BaseModel):
    """Validated, provider-neutral facts required by the Backend transition."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    address: str
    operating_system: str
    distribution: str
    os_version: str
    architecture: str
    cpu_count: int = Field(ge=1)
    memory_bytes: int = Field(ge=1)
    available_storage_bytes: int = Field(ge=1)
    docker_version: str | None = Field(max_length=200)

    @field_validator("address")
    @classmethod
    def public_address(cls, value: str) -> str:
        try:
            address = ipaddress.ip_address(value)
        except ValueError as error:
            raise ValueError("Verification address must be an IP address") from error
        if not address.is_global:
            raise ValueError("Verification address must be globally routable")
        return value

    @field_validator("operating_system")
    @classmethod
    def supported_operating_system(cls, value: str) -> str:
        if value != "Linux":
            raise ValueError("Verification operating system is unsupported")
        return value

    @field_validator("distribution")
    @classmethod
    def valid_distribution(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", value):
            raise ValueError("Verification distribution is invalid")
        return value

    @field_validator("os_version")
    @classmethod
    def valid_os_version(cls, value: str) -> str:
        if not value or len(value) > 100:
            raise ValueError("Verification OS version is invalid")
        return value

    @field_validator("architecture")
    @classmethod
    def supported_architecture(cls, value: str) -> str:
        if value not in {"x86_64", "aarch64", "arm64"}:
            raise ValueError("Verification architecture is unsupported")
        return value


class ServerVerificationCommand(BaseModel):
    """Versioned Worker command with Backend-owned identity and server fence."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    operation_id: UUID
    generation: int = Field(ge=0)
    expected_server_version: int = Field(ge=0)
    deadline_at: datetime

    @field_validator("deadline_at")
    @classmethod
    def aware_deadline(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Server verification deadline must include a timezone")
        return value


class ServerVerificationContextRequest(BaseModel):
    """Private request for a short lived, authorized Worker execution context."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    operation_id: UUID
    generation: int = Field(ge=0, strict=True)
    expected_server_version: int = Field(ge=0, strict=True)


class ServerVerificationContext(BaseModel):
    """Credential-bearing context returned only to an authenticated Worker."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    server_id: UUID
    organization_id: UUID
    expected_server_version: int = Field(ge=0)
    hostname: str
    port: int = Field(ge=1, le=65535)
    username: str
    host_key_fingerprint: str
    private_key: SecretStr = Field(repr=False)

    @field_serializer("private_key")
    def serialize_private_key(self, value: SecretStr) -> str:
        return value.get_secret_value()


class ServerVerificationResultMessage(BaseModel):
    """Versioned Backend projection update emitted by Worker."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    operation_id: UUID
    generation: int = Field(ge=0)
    expected_server_version: int = Field(ge=0)
    outcome: ServerVerificationOutcome
    # A request can expire before the Worker has claimed its first attempt.
    attempt: int = Field(ge=0, le=3)
    error_code: str | None = Field(default=None, pattern=r"[a-z][a-z0-9_]{0,79}")
    observations: ServerVerificationObservations | None = None
    occurred_at: datetime

    @model_validator(mode="after")
    def valid_observations(self) -> "ServerVerificationResultMessage":
        if self.outcome is ServerVerificationOutcome.SUCCEEDED and self.observations is None:
            raise ValueError("Successful server verification requires observations")
        if (
            self.outcome is not ServerVerificationOutcome.SUCCEEDED
            and self.observations is not None
        ):
            raise ValueError("Only successful server verification can include observations")
        if self.attempt == 0 and not (
            self.outcome is ServerVerificationOutcome.FAILED
            and self.error_code == "deadline_expired"
        ):
            raise ValueError("A zero-attempt result must report deadline expiry")
        return self


RESOURCE_OPERATION_TOPIC = "resource.operation.execute.v1"
SERVER_VERIFY_TOPIC = "server.verify.v1"
SERVER_VERIFY_V2_TOPIC = "server.verify.v2"
SERVER_VERIFY_RESULT_TOPIC = "server.verify.result.v1"
SERVER_CONFIGURE_TOPIC = "server.configure.v1"
TERRAFORM_PLAN_TOPIC = "terraform.plan.v1"
TERRAFORM_APPLY_TOPIC = "terraform.apply.v1"


def resource_operation(operation_id: UUID, attempt: int = 0) -> ExecutionMessage:
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
        raise ValueError("Resource operation attempt must be a non-negative integer")
    return ExecutionMessage(
        topic=RESOURCE_OPERATION_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:resource-operation:{operation_id}:{attempt}",
        ),
        payload={"operation_id": str(operation_id)},
    )


def verify_customer_server(operation_id: UUID, generation: int = 0) -> ExecutionMessage:
    return ExecutionMessage(
        topic=SERVER_VERIFY_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:vps-verification:{operation_id}:{generation}",
        ),
        payload={"operation_id": str(operation_id)},
    )


def verify_customer_server_v2(
    operation_id: UUID, generation: int, expected_server_version: int, deadline_at: datetime
) -> ExecutionMessage:
    """Explicitly fence a Worker verification request with Backend-owned identity."""
    command = ServerVerificationCommand(
        operation_id=operation_id,
        generation=generation,
        expected_server_version=expected_server_version,
        deadline_at=deadline_at,
    )
    return ExecutionMessage(
        topic=SERVER_VERIFY_V2_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:vps-verification:v2:{operation_id}:{generation}",
        ),
        payload=command.model_dump(mode="json"),
    )


def configure_customer_server(operation_id: UUID, generation: int = 0) -> ExecutionMessage:
    return ExecutionMessage(
        topic=SERVER_CONFIGURE_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:vps-configuration:{operation_id}:{generation}",
        ),
        payload={"operation_id": str(operation_id)},
    )


def plan_customer_terraform(run_id: UUID, dispatch_generation: int) -> ExecutionMessage:
    return _terraform_message(run_id, "plan", dispatch_generation)


def apply_customer_terraform(run_id: UUID, dispatch_generation: int) -> ExecutionMessage:
    return _terraform_message(run_id, "apply", dispatch_generation)


def _terraform_message(run_id: UUID, stage: str, dispatch_generation: int) -> ExecutionMessage:
    topic = TERRAFORM_PLAN_TOPIC if stage == "plan" else TERRAFORM_APPLY_TOPIC
    return ExecutionMessage(
        topic=topic,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:terraform:{run_id}:{stage}:{dispatch_generation}",
        ),
        payload={"run_id": str(run_id)},
    )
