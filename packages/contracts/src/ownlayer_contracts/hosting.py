"""Versioned hosting execution messages."""

from datetime import datetime
from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ownlayer_contracts import ExecutionMessage
from ownlayer_contracts.source_control import SourcePreparationObservation


class HostingExecutionContextRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    revision: int = Field(ge=1)


class HostingRuntimeVariable(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: str = Field(pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")
    public_value: str | None = Field(default=None, max_length=4096, repr=False)
    secret_configured: bool


class HostingHealthCheck(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    timeout_seconds: int = Field(ge=1, le=120)


class HostingDatabaseDependency(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    kind: Literal["postgres"]
    version: str = Field(pattern=r"^[0-9]{1,3}(?:\.[0-9]{1,3})?$")


class HostingDeploymentSpecification(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    service_name: str = Field(pattern=r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
    dockerfile: str = Field(min_length=1, max_length=255)
    build_context: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    health_check: HostingHealthCheck
    dependencies: tuple[HostingDatabaseDependency, ...]
    environment: tuple[HostingRuntimeVariable, ...]


class HostingServiceContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    service_id: UUID
    source_repository_id: UUID
    configuration_revision: int = Field(ge=1)
    specification: HostingDeploymentSpecification


class HostingBlueprintParametersContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    service_id: UUID
    development_environment_id: UUID
    production_environment_id: UUID
    development_server_id: UUID
    production_server_id: UUID
    development_domain: str
    production_domain: str
    development_host_key_fingerprint: str
    production_host_key_fingerprint: str
    service_configuration_revision: int = Field(ge=1)


class HostingConfigurationPublicationExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    revision: int = Field(ge=1)
    blueprint_id: str
    blueprint_version: str
    parameters: HostingBlueprintParametersContext
    service: HostingServiceContext
    repository_slug: str = Field(min_length=3, max_length=201)
    default_branch: str = Field(min_length=1, max_length=255)
    installation_id: int = Field(ge=1)
    source_commit_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    source_inspection: SourcePreparationObservation


class HostingDeliveryEnvironmentContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    environment_id: UUID
    server_id: UUID
    name: Literal["development", "production"]
    domain: str = Field(min_length=1, max_length=253)
    required_reviewer_ids: tuple[int, ...] = ()
    ssh_username: str = Field(min_length=1, max_length=64)


class HostingDeliveryServerContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    server_id: UUID
    server_version: int = Field(ge=1)
    verified: bool
    configuration_succeeded: bool


class HostingDeliveryConfigurationExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    revision: int = Field(ge=1)
    repository_slug: str = Field(min_length=3, max_length=201)
    installation_id: int = Field(ge=1)
    environments: tuple[HostingDeliveryEnvironmentContext, HostingDeliveryEnvironmentContext]
    servers: tuple[HostingDeliveryServerContext, HostingDeliveryServerContext]


class HostingDisconnectionExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    revision: int = Field(ge=1)
    repository_slug: str = Field(min_length=3, max_length=201)
    installation_id: int = Field(ge=1)


HOSTING_CONFIGURATION_PUBLISH_TOPIC = "hosting.configuration.publish.v1"
HOSTING_DELIVERY_CONFIGURE_TOPIC = "hosting.delivery.configure.v1"
HOSTING_DELIVERY_DISCONNECT_TOPIC = "hosting.delivery.disconnect.v1"
HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC = "hosting.configuration.publish.result.v1"
HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC = "hosting.delivery.configure.result.v1"
HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC = "hosting.delivery.disconnect.result.v1"


class HostingExecutionResultMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    revision: int = Field(ge=1)
    outcome: Literal["succeeded", "failed"]
    occurred_at: datetime
    error_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")

    @field_validator("occurred_at")
    @classmethod
    def timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Result timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def failure_code_matches_outcome(self) -> Self:
        if (self.outcome == "failed") != (self.error_code is not None):
            raise ValueError("Hosting result outcome and failure code do not match")
        return self


class HostingConfigurationPublicationResultMessage(HostingExecutionResultMessage):
    pull_request_number: int | None = Field(default=None, ge=1)
    branch: str | None = Field(default=None, min_length=1, max_length=255)
    pull_request_url: str | None = Field(default=None, min_length=1, max_length=2048)
    head_commit_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40,64}$")

    @model_validator(mode="after")
    def publication_fields_match_outcome(self) -> Self:
        provider_fields = (
            self.pull_request_number,
            self.branch,
            self.pull_request_url,
            self.head_commit_sha,
        )
        if self.outcome == "succeeded":
            if not all(provider_fields):
                raise ValueError("Successful publication requires pull request details")
        elif any(item is not None for item in provider_fields):
            raise ValueError("Failed publication cannot contain pull request details")
        return self


def publish_hosting_configuration(project_id: UUID, revision: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=HOSTING_CONFIGURATION_PUBLISH_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL, f"developers-hub:hosting-publication:{project_id}:{revision}"
        ),
        payload={"project_id": str(project_id), "revision": revision},
    )


def configure_hosting_delivery(project_id: UUID, revision: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=HOSTING_DELIVERY_CONFIGURE_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:hosting-delivery-configure:{project_id}:{revision}",
        ),
        payload={"project_id": str(project_id), "revision": revision},
    )


def disconnect_hosting_delivery(project_id: UUID, revision: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=HOSTING_DELIVERY_DISCONNECT_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:hosting-delivery-disconnect:{project_id}:{revision}",
        ),
        payload={"project_id": str(project_id), "revision": revision},
    )


def hosting_result(topic: str, project_id: UUID, revision: int) -> ExecutionMessage:
    result_topics = {
        HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
        HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
        HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC,
    }
    if topic not in result_topics or revision < 1:
        raise ValueError("Hosting result identity is invalid")
    return ExecutionMessage(
        topic=topic,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:hosting-result:{topic}:{project_id}:{revision}",
        ),
        payload={"project_id": str(project_id), "revision": revision},
    )


def hosting_configuration_publication_result(
    message: HostingConfigurationPublicationResultMessage,
) -> ExecutionMessage:
    return _result_message(HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC, message)


def hosting_delivery_configuration_result(
    message: HostingExecutionResultMessage,
) -> ExecutionMessage:
    return _result_message(HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC, message)


def hosting_delivery_disconnection_result(
    message: HostingExecutionResultMessage,
) -> ExecutionMessage:
    return _result_message(HOSTING_DELIVERY_DISCONNECT_RESULT_TOPIC, message)


def _result_message(topic: str, message: HostingExecutionResultMessage) -> ExecutionMessage:
    return ExecutionMessage(
        topic=topic,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:hosting-result:{topic}:{message.project_id}:{message.revision}",
        ),
        payload=message.model_dump(mode="json"),
    )
