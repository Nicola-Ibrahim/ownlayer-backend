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

from ownlayer_contracts import ExecutionMessage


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
    error_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")
    observations: ServerVerificationObservations | None = None
    occurred_at: datetime

    @field_validator("occurred_at")
    @classmethod
    def aware_occurrence_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Verification result timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def valid_observations(self) -> ServerVerificationResultMessage:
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


class ServerConfigurationCommand(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    operation_id: UUID
    generation: int = Field(ge=0)
    expected_server_version: int = Field(ge=0)
    deadline_at: datetime

    @field_validator("deadline_at")
    @classmethod
    def aware_configuration_deadline(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Server configuration deadline must include a timezone")
        return value


class ServerConfigurationContextRequest(ServerConfigurationCommand):
    pass


class HostingServerCredentialContextRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    project_id: UUID
    onboarding_revision: int = Field(ge=0)
    server_id: UUID
    expected_server_version: int = Field(ge=0)


class HostingServerCredentialContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    project_id: UUID
    onboarding_revision: int = Field(ge=0)
    server_id: UUID
    expected_server_version: int = Field(ge=0)
    hostname: str
    port: int = Field(ge=1, le=65535)
    username: str
    host_key_fingerprint: str
    private_key: SecretStr = Field(repr=False)

    @field_serializer("private_key")
    def serialize_private_key(self, value: SecretStr) -> str:
        return value.get_secret_value()


class ServerConfigurationContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    operation_id: UUID
    generation: int = Field(ge=0)
    expected_server_version: int = Field(ge=0)
    server_id: UUID
    organization_id: UUID
    hostname: str
    port: int = Field(ge=1, le=65535)
    username: str
    host_key_fingerprint: str
    management_private_key: SecretStr = Field(repr=False)
    deployment_public_key: str

    @field_serializer("management_private_key")
    def serialize_management_key(self, value: SecretStr) -> str:
        return value.get_secret_value()


class ServerConfigurationResultMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    operation_id: UUID
    generation: int = Field(ge=0)
    expected_server_version: int = Field(ge=0)
    attempt: int = Field(ge=0, le=3)
    outcome: str = Field(pattern=r"^(succeeded|failed|retry_scheduled)$")
    error_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")
    occurred_at: datetime

    @field_validator("occurred_at")
    @classmethod
    def aware_configuration_result(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Configuration result timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def valid_configuration_result(self) -> ServerConfigurationResultMessage:
        if (self.outcome in {"failed", "retry_scheduled"}) != (self.error_code is not None):
            raise ValueError("Configuration failure outcomes require exactly one error code")
        if self.attempt == 0 and not (
            self.outcome == "failed"
            and self.error_code in {"deadline_expired", "attempts_exhausted"}
        ):
            raise ValueError("A zero-attempt configuration result must report expiry")
        return self


class TerraformExecutionCommand(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    run_id: UUID
    generation: int = Field(ge=0)
    stage: str = Field(pattern=r"^(plan|apply)$")
    stack_revision: int = Field(ge=1)
    expected_stack_version: int = Field(ge=1)
    deadline_at: datetime

    @field_validator("deadline_at")
    @classmethod
    def aware_terraform_deadline(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Terraform execution deadline must include a timezone")
        return value


class TerraformExecutionContextRequest(TerraformExecutionCommand):
    pass


class TerraformExecutionConfiguration(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    ssh_public_key: str
    management_cidr: str
    network_cidr: str
    instance_type: str
    database_storage_gib: int = Field(ge=20, le=1000)


class TerraformExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    run_id: UUID
    generation: int = Field(ge=0)
    stage: str = Field(pattern=r"^(plan|apply)$")
    organization_id: UUID
    stack_id: UUID
    connection_id: UUID
    stack_revision: int = Field(ge=1)
    stack_version: int = Field(ge=1)
    connection_version: int = Field(ge=0)
    role_arn: str
    external_id: SecretStr = Field(repr=False)
    region: str
    state_bucket: str
    state_key_prefix: str
    stack_name: str
    blueprint: str
    blueprint_version: str
    configuration: TerraformExecutionConfiguration
    plan_digest: str | None = None
    plan_storage_key: str | None = None
    approved: bool

    @field_serializer("external_id")
    def serialize_external_id(self, value: SecretStr) -> str:
        return value.get_secret_value()


class TerraformExecutionResultMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    run_id: UUID
    generation: int = Field(ge=0)
    stage: str = Field(pattern=r"^(plan|apply)$")
    stack_revision: int = Field(ge=1)
    stack_version: int = Field(ge=1)
    connection_version: int = Field(ge=0)
    attempt: int = Field(ge=0, le=5)
    outcome: str = Field(pattern=r"^(succeeded|failed)$")
    error_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")
    plan_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    plan_storage_key: str | None = None
    plan_summary: tuple[str, ...] | None = None
    outputs: dict[str, str] | None = None
    occurred_at: datetime

    @field_validator("occurred_at")
    @classmethod
    def aware_terraform_result(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Terraform result timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def valid_terraform_result(self) -> TerraformExecutionResultMessage:
        if (self.outcome == "failed") != (self.error_code is not None):
            raise ValueError("Failed Terraform outcomes require exactly one error code")
        if self.attempt == 0 and not (
            self.outcome == "failed"
            and self.error_code in {"deadline_expired", "attempts_exhausted"}
        ):
            raise ValueError("A zero-attempt Terraform result must report expiry")
        if self.stage == "plan" and self.outcome == "succeeded":
            if (
                self.plan_digest is None
                or self.plan_storage_key is None
                or self.plan_summary is None
            ):
                raise ValueError("Successful Terraform plan requires its exact artifact")
            if self.outputs is not None:
                raise ValueError("Terraform plan cannot include apply outputs")
        elif self.stage == "apply" and self.outcome == "succeeded":
            if self.outputs is None or self.plan_digest is None:
                raise ValueError("Successful Terraform apply requires outputs and approved digest")
            if self.plan_storage_key is not None or self.plan_summary is not None:
                raise ValueError("Terraform apply cannot replace its plan artifact")
        elif any(
            value is not None
            for value in (
                self.plan_digest,
                self.plan_storage_key,
                self.plan_summary,
                self.outputs,
            )
        ):
            raise ValueError("Failed Terraform result cannot include provider observations")
        return self


SERVER_VERIFY_V2_TOPIC = "server.verify.v2"
SERVER_VERIFY_RESULT_TOPIC = "server.verify.result.v1"
SERVER_CONFIGURE_TOPIC = "server.configure.v1"
SERVER_CONFIGURE_RESULT_TOPIC = "server.configure.result.v1"
TERRAFORM_PLAN_TOPIC = "terraform.plan.v1"
TERRAFORM_APPLY_TOPIC = "terraform.apply.v1"
TERRAFORM_RESULT_TOPIC = "terraform.result.v1"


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


def configure_customer_server(
    operation_id: UUID,
    generation: int = 0,
    expected_server_version: int = 0,
    deadline_at: datetime | None = None,
) -> ExecutionMessage:
    if deadline_at is None:
        raise ValueError("A server configuration deadline is required")
    command = ServerConfigurationCommand(
        operation_id=operation_id,
        generation=generation,
        expected_server_version=expected_server_version,
        deadline_at=deadline_at,
    )
    return ExecutionMessage(
        topic=SERVER_CONFIGURE_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:vps-configuration:{operation_id}:{generation}",
        ),
        payload=command.model_dump(mode="json"),
    )


def plan_customer_terraform(
    run_id: UUID,
    dispatch_generation: int,
    stack_revision: int = 1,
    expected_stack_version: int = 1,
    deadline_at: datetime | None = None,
) -> ExecutionMessage:
    return _terraform_message(
        run_id, "plan", dispatch_generation, stack_revision, expected_stack_version, deadline_at
    )


def apply_customer_terraform(
    run_id: UUID,
    dispatch_generation: int,
    stack_revision: int = 1,
    expected_stack_version: int = 1,
    deadline_at: datetime | None = None,
) -> ExecutionMessage:
    return _terraform_message(
        run_id, "apply", dispatch_generation, stack_revision, expected_stack_version, deadline_at
    )


def _terraform_message(
    run_id: UUID,
    stage: str,
    dispatch_generation: int,
    stack_revision: int,
    expected_stack_version: int,
    deadline_at: datetime | None,
) -> ExecutionMessage:
    if deadline_at is None:
        raise ValueError("A Terraform execution deadline is required")
    command = TerraformExecutionCommand(
        run_id=run_id,
        generation=dispatch_generation,
        stage=stage,
        stack_revision=stack_revision,
        expected_stack_version=expected_stack_version,
        deadline_at=deadline_at,
    )
    topic = TERRAFORM_PLAN_TOPIC if stage == "plan" else TERRAFORM_APPLY_TOPIC
    return ExecutionMessage(
        topic=topic,
        message_id=uuid5(
            NAMESPACE_URL,
            "developers-hub:terraform:"
            f"{run_id}:{stage}:{dispatch_generation}:{expected_stack_version}",
        ),
        payload=command.model_dump(mode="json"),
    )
