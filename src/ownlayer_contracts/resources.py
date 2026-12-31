"""Versioned resource execution and result contracts."""

import ipaddress
import re
from datetime import datetime
from typing import Annotated, Literal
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

RESOURCE_OPERATION_TOPIC = "resource.operation.execute.v1"
RESOURCE_OPERATION_RESULT_TOPIC = "resource.operation.result.v1"


class ResourceExecutionContextRequest(BaseModel):
    """Private request for a current Backend-authorized resource execution context."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation_id: UUID


class ProviderResourceObservation(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    resource_ids: tuple[UUID, ...] = Field(max_length=10000)

    @field_validator("resource_ids", mode="before")
    @classmethod
    def json_array_to_tuple(cls, value: object) -> object:
        if not isinstance(value, list):
            return value
        try:
            return tuple(UUID(item) if isinstance(item, str) else item for item in value)
        except AttributeError, TypeError, ValueError:
            raise ValueError("Provider resource observations contain invalid identifiers") from None

    @field_validator("resource_ids")
    @classmethod
    def unique_resource_ids(cls, values: tuple[UUID, ...]) -> tuple[UUID, ...]:
        if len(set(values)) != len(values):
            raise ValueError("Provider resource observations contain duplicate identifiers")
        return values


class ResourceReconciliationRequest(BaseModel):
    """Provider discovery snapshot used to enqueue Backend-owned transitions."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    observations: tuple[ProviderResourceObservation, ...] = Field(min_length=1, max_length=32)

    @field_validator("observations", mode="before")
    @classmethod
    def json_array_to_tuple(cls, value: object) -> object:
        return tuple(value) if isinstance(value, list) else value

    @field_validator("observations")
    @classmethod
    def unique_targets(
        cls, values: tuple[ProviderResourceObservation, ...]
    ) -> tuple[ProviderResourceObservation, ...]:
        if len({item.target_id for item in values}) != len(values):
            raise ValueError("Resource reconciliation targets are duplicated")
        if sum(len(item.resource_ids) for item in values) > 10_000:
            raise ValueError("Resource reconciliation snapshot is too large")
        return values


class DatabaseRuntimeContextRequest(BaseModel):
    """Private request for a deployment's authorized database resource inputs."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    environment_id: UUID
    deployment_id: UUID
    resource_id: UUID
    target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    database_version: str = Field(pattern=r"^[0-9]{1,3}(?:\.[0-9]{1,3})?$")


class DatabaseRuntimeContext(BaseModel):
    """Minimum database access data for one authorized deployment execution."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    resource_id: UUID
    installation_id: UUID
    generation: int = Field(ge=1)
    target_id: str
    provider_id: str
    database_user: str
    database_name: str
    database_password: SecretStr = Field(repr=False)

    @field_serializer("database_password")
    def serialize_password(self, value: SecretStr) -> str:
        return value.get_secret_value()


class DatabaseExecutionSpecification(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    kind: Literal["database"]
    template_id: str
    version: str
    target_id: str
    size_id: str
    cpu_millis: int = Field(ge=0)
    memory_bytes: int = Field(ge=0)
    storage_bytes: int = Field(ge=0)


class VirtualMachineExecutionSpecification(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    kind: Literal["virtual_machine"]
    template_id: str
    version: str
    target_id: str
    size_id: str
    cpu_millis: int = Field(ge=0)
    memory_bytes: int = Field(ge=0)
    storage_bytes: int = Field(ge=0)
    image_id: str
    image_owner_id: str
    network_profile_id: str


ResourceExecutionSpecification = Annotated[
    DatabaseExecutionSpecification | VirtualMachineExecutionSpecification,
    Field(discriminator="kind"),
]


class ResourceExecutionContext(BaseModel):
    """Short lived execution inputs returned only to an authenticated Worker."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    operation_id: UUID
    resource_id: UUID
    installation_id: UUID
    generation: int = Field(ge=1)
    attempt: int = Field(ge=0)
    next_attempt_at: datetime
    deadline_at: datetime
    action: Literal["provision", "delete", "reconcile"]
    target_id: str
    specification: ResourceExecutionSpecification
    provider_id: str | None = None
    database_user: str | None = None
    database_name: str | None = None
    database_password: SecretStr | None = Field(default=None, repr=False)
    database_administrator_password: SecretStr | None = Field(default=None, repr=False)

    @field_serializer("database_password", "database_administrator_password")
    def serialize_secret(self, value: SecretStr | None) -> str | None:
        return None if value is None else value.get_secret_value()

    @model_validator(mode="after")
    def valid_execution_inputs(self) -> ResourceExecutionContext:
        for value, name in (
            (self.next_attempt_at, "next-attempt time"),
            (self.deadline_at, "deadline"),
        ):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"Resource execution {name} must include a timezone")
        if self.target_id != self.specification.target_id:
            raise ValueError("Resource execution target does not match its specification")
        if self.next_attempt_at >= self.deadline_at:
            raise ValueError("Resource execution is scheduled after its deadline")
        credentials = (
            self.database_user,
            self.database_name,
            self.database_password,
            self.database_administrator_password,
        )
        expects_credentials = self.action != "delete" and isinstance(
            self.specification, DatabaseExecutionSpecification
        )
        has_complete_credentials = all(value is not None for value in credentials)
        has_any_credentials = any(value is not None for value in credentials)
        if (expects_credentials and not has_complete_credentials) or (
            not expects_credentials and has_any_credentials
        ):
            raise ValueError("Resource execution credentials must be complete")
        return self


class ResourceProviderEndpointMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    host: str
    port: int = Field(ge=1, le=65535)
    provider_id: str | None = None

    @field_validator("host")
    @classmethod
    def valid_host(cls, value: str) -> str:
        if not value or value != value.strip() or any(character.isspace() for character in value):
            raise ValueError("Resource endpoint host is invalid")
        try:
            ipaddress.ip_address(value)
        except ValueError:
            if len(value) > 253 or any(
                re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label) is None
                for label in value.split(".")
            ):
                raise ValueError("Resource endpoint host is invalid") from None
        return value

    @field_validator("provider_id")
    @classmethod
    def valid_provider_id(cls, value: str | None) -> str | None:
        if value is not None and (
            not value
            or value != value.strip()
            or len(value) > 255
            or any(character.isspace() or ord(character) < 32 for character in value)
        ):
            raise ValueError("Resource provider ID is invalid")
        return value


class ResourceExecutionResultMessage(BaseModel):
    """Safe provider outcome used by Backend to apply business transitions."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    operation_id: UUID
    resource_id: UUID
    generation: int = Field(ge=1)
    action: Literal["provision", "delete", "reconcile"]
    outcome: Literal["succeeded", "failed", "uncertain"]
    attempt: int = Field(ge=1)
    endpoint: ResourceProviderEndpointMessage | None = None
    provider_absent: bool | None = None
    outstanding_provider_operations: bool = False
    error_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")
    occurred_at: datetime

    @field_validator("occurred_at")
    @classmethod
    def aware_occurrence_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Resource result timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def valid_observation(self) -> ResourceExecutionResultMessage:
        if self.action == "delete":
            if self.endpoint is not None or self.provider_absent is None:
                raise ValueError("Deletion result requires only a provider absence observation")
            if self.outcome == "succeeded" and (
                not self.provider_absent or self.outstanding_provider_operations
            ):
                raise ValueError(
                    "Successful deletion requires confirmed absence without active work"
                )
        elif self.provider_absent is not None:
            raise ValueError("Non-deletion result cannot contain provider absence")
        elif self.outstanding_provider_operations:
            raise ValueError("Non-deletion result cannot report outstanding delete work")
        elif self.outcome == "succeeded" and self.endpoint is None:
            raise ValueError("Successful provisioning or reconciliation requires an endpoint")
        if (self.outcome == "succeeded") != (self.error_code is None):
            raise ValueError("Resource execution result outcome and error code are incompatible")
        return self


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


def resource_operation_result(
    result: ResourceExecutionResultMessage,
) -> ExecutionMessage:
    return ExecutionMessage(
        topic=RESOURCE_OPERATION_RESULT_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:resource-operation-result:{result.operation_id}:"
            f"{result.generation}:{result.attempt}:{result.action}",
        ),
        payload={"result": result.model_dump_json()},
    )
