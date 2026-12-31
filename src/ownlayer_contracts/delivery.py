"""Versioned build, deployment and preview execution messages."""

from datetime import datetime
from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ownlayer_contracts import ExecutionMessage

IMAGE_BUILD_TOPIC = "image.build.v1"
IMAGE_BUILD_WORKFLOW_TOPIC = "image.build.workflow.v1"
IMAGE_BUILD_CANCEL_TOPIC = "image.build.cancel.v1"
IMAGE_BUILD_RESULT_TOPIC = "image.build.result.v1"
APPLICATION_DEPLOY_RESULT_TOPIC = "application.deploy.result.v1"
DEPLOYMENT_RUNTIME_CONTEXT_PATH = "/internal/delivery/deployments/runtime-context"
CUSTOMER_WORKFLOW_DEPLOYMENT_CONTEXT_PATH = "/internal/delivery/deployments/workflow-context"
PREVIEW_DEPLOYMENT_SCHEDULE_PATH = "/internal/delivery/previews/schedule"
APPLICATION_DEPLOY_TOPIC = "application.deploy.v1"
APPLICATION_DEPLOY_WORKFLOW_TOPIC = "application.deploy.workflow.v1"
PREVIEW_DEPLOY_TOPIC = "preview.deploy.v1"
PREVIEW_CLEANUP_TOPIC = "preview.cleanup.v1"
PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC = (
    "onboarding.production-deployment.completed.result.v1"
)
CUSTOMER_DEPLOYMENT_RESULT_TOPIC = "application.deploy.workflow.result.v1"


class ImageBuildExecutionContextRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    build_id: UUID
    generation: int = Field(ge=1)


class DeploymentRuntimeContextRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    generation: int = Field(ge=1)


class CustomerWorkflowDeploymentContextRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    generation: int = Field(ge=1)


class CustomerWorkflowDeploymentContext(BaseModel):
    """Immutable Backend snapshot for one customer-owned workflow observation."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    project_id: UUID
    repository_id: UUID
    build_id: UUID
    project_environment_id: UUID
    generation: int = Field(ge=1)
    version: int = Field(ge=0)
    attempt: int = Field(ge=0)
    status: Literal["requested", "deploying", "verifying"]
    source_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    configuration_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    image_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    service_name: str = Field(pattern=r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
    external_workflow_run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")

    @model_validator(mode="after")
    def run_matches_state(self) -> Self:
        if self.status == "requested" and self.external_workflow_run_id is not None:
            raise ValueError("Requested workflow deployment cannot already have a run")
        if self.status == "verifying" and self.external_workflow_run_id is None:
            raise ValueError("Workflow health verification requires a provider run")
        return self


class PreviewDeploymentScheduleRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    environment_id: UUID
    build_id: UUID


class PreviewDeploymentScheduleResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    environment_id: UUID
    build_id: UUID
    generation: int = Field(ge=1)


class DeploymentRuntimeVariableContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    name: str = Field(pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")
    public_value: str | None = Field(default=None, repr=False, max_length=4096)
    resource_id: UUID | None = None

    @model_validator(mode="after")
    def has_one_value_source(self) -> Self:
        if (self.public_value is None) == (self.resource_id is None):
            raise ValueError("Deployment runtime variable requires exactly one value source")
        if self.public_value is not None and any(
            ord(character) < 32 or ord(character) == 127 for character in self.public_value
        ):
            raise ValueError("Deployment public runtime value contains control characters")
        return self


class DeploymentEndpointContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    url: str = Field(pattern=r"^https://[^\s/?#]+(?:/[^?#]*)?$")
    routing_reference: str = Field(min_length=1, max_length=128)


class CustomerWorkflowDeploymentResultMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    deployment_id: UUID
    project_id: UUID
    project_environment_id: UUID
    generation: int = Field(ge=1)
    expected_version: int = Field(ge=0)
    attempt: int = Field(ge=1)
    status: Literal["not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"]
    observed_at: datetime
    run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    endpoint: DeploymentEndpointContext | None = None
    failure_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")

    @model_validator(mode="after")
    def valid_observation(self) -> Self:
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("Customer workflow observation timestamp must be timezone aware")
        if self.status == "not_found" and self.run_id is not None:
            raise ValueError("Missing workflow cannot report a run id")
        if (
            self.status in {"queued", "in_progress", "awaiting_result", "succeeded"}
            and self.run_id is None
        ):
            raise ValueError("Observed workflow status requires its run id")
        if (self.status == "succeeded") != (self.endpoint is not None):
            raise ValueError("Successful workflow status must match endpoint presence")
        if (self.status == "failed") != (self.failure_code is not None):
            raise ValueError("Failed workflow status must match safe failure code presence")
        return self


class DeploymentRuntimeContext(BaseModel):
    """Backend-approved immutable provider input for one deployment operation."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    deployment_id: UUID
    project_id: UUID
    environment_id: UUID
    repository_id: UUID
    build_id: UUID
    generation: int = Field(ge=1)
    version: int = Field(ge=0)
    attempt: int = Field(ge=0)
    status: Literal["deploying", "verifying", "deleting"]
    target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    image_registry: str = Field(min_length=1, max_length=255)
    image_repository: str = Field(min_length=1, max_length=512)
    image_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    source_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    configuration_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    service_name: str = Field(pattern=r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
    port: int = Field(ge=1, le=65535)
    cpu_millis: int = Field(ge=1)
    memory_bytes: int = Field(ge=1)
    health_path: str = Field(min_length=1, max_length=1024)
    health_timeout_seconds: int = Field(ge=1, le=120)
    endpoint: DeploymentEndpointContext | None = None
    database_version: str | None = Field(default=None, pattern=r"^[0-9]{1,3}(?:\.[0-9]{1,3})?$")
    variables: tuple[DeploymentRuntimeVariableContext, ...]

    @model_validator(mode="after")
    def valid_dependencies(self) -> Self:
        if (self.status == "verifying") != (self.endpoint is not None):
            raise ValueError("Deployment endpoint must match its verification state")
        if len({item.name for item in self.variables}) != len(self.variables):
            raise ValueError("Deployment runtime variables must have unique names")
        references = tuple(item for item in self.variables if item.resource_id is not None)
        if self.database_version is None:
            if references:
                raise ValueError(
                    "Deployment runtime resource references require a database version"
                )
        elif (
            len(references) != 1
            or references[0].name != "DATABASE_URL"
            or self.variables[-1].resource_id != references[0].resource_id
        ):
            raise ValueError("Deployment database runtime reference is incompatible")
        return self


class DeploymentExecutionResultMessage(BaseModel):
    """Bounded provider observation returned by Worker for one Backend operation."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    deployment_id: UUID
    project_id: UUID
    environment_id: UUID
    generation: int = Field(ge=1)
    expected_version: int = Field(ge=0)
    attempt: int = Field(ge=1)
    operation: Literal["deploying", "verifying", "deleting"]
    outcome: Literal["succeeded", "failed"]
    started_at: datetime
    completed_at: datetime
    endpoint: DeploymentEndpointContext | None = None
    healthy: bool | None = None
    provider_absent: bool | None = None
    failure_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")
    log_content: str | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def valid_observation(self) -> Self:
        if (
            self.started_at.tzinfo is None
            or self.started_at.utcoffset() is None
            or self.completed_at.tzinfo is None
            or self.completed_at.utcoffset() is None
            or self.completed_at < self.started_at
        ):
            raise ValueError("Deployment result timestamps must be ordered and timezone aware")
        observations = (self.endpoint, self.healthy, self.provider_absent)
        if self.outcome == "failed":
            if self.failure_code is None or any(item is not None for item in observations):
                raise ValueError("Failed deployment result must contain only a safe failure code")
        elif self.failure_code is not None:
            raise ValueError("Successful deployment result cannot include a failure code")
        elif self.operation == "deploying":
            if (
                self.endpoint is None
                or self.healthy is not None
                or self.provider_absent is not None
            ):
                raise ValueError("Deploy result requires exactly one endpoint")
        elif self.operation == "verifying":
            if (
                self.healthy is None
                or self.endpoint is not None
                or self.provider_absent is not None
            ):
                raise ValueError("Health result requires exactly one health observation")
        elif self.provider_absent is None or self.endpoint is not None or self.healthy is not None:
            raise ValueError("Cleanup result requires exactly one absence observation")
        if self.log_content is not None and len(self.log_content.encode("utf-8")) > 65_536:
            raise ValueError("Deployment result log exceeds the transfer limit")
        return self


def deployment_execution_result(result: DeploymentExecutionResultMessage) -> ExecutionMessage:
    return ExecutionMessage(
        topic=APPLICATION_DEPLOY_RESULT_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:deployment-result:{result.deployment_id}:{result.generation}:"
            f"{result.expected_version}:{result.operation}:{result.attempt}",
        ),
        payload={"result": result.model_dump_json()},
    )


def customer_workflow_deployment_result(
    result: CustomerWorkflowDeploymentResultMessage,
) -> ExecutionMessage:
    return ExecutionMessage(
        topic=CUSTOMER_DEPLOYMENT_RESULT_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:customer-deployment-result:{result.deployment_id}:{result.generation}:"
            f"{result.expected_version}:{result.attempt}",
        ),
        payload={"result": result.model_dump_json()},
    )


class ImageBuildExecutionContext(BaseModel):
    """Validated immutable input for one accepted image build."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    build_id: UUID
    project_id: UUID
    repository_id: UUID
    generation: int = Field(ge=1)
    version: int = Field(ge=0)
    attempt: int = Field(ge=0)
    status: Literal["queued", "running", "cancelled"] = "queued"
    source_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    configuration_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    architecture: Literal["linux_amd64", "linux_arm64"]
    dockerfile_path: str = Field(min_length=1, max_length=255)
    build_context: str = Field(min_length=1, max_length=255)
    target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    execution_strategy: Literal["hub_managed", "customer_github_actions"]
    service_id: UUID | None = None
    service_configuration_revision: int | None = Field(default=None, ge=1)
    service_name: str | None = Field(
        default=None, pattern=r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
    )
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @model_validator(mode="after")
    def service_snapshot_is_complete(self) -> Self:
        if (self.service_id is None) != (self.service_configuration_revision is None):
            raise ValueError("Build service configuration identity is incomplete")
        if (self.service_id is None) != (self.service_name is None):
            raise ValueError("Build service configuration snapshot is incomplete")
        if self.build_context != "." and not self.dockerfile_path.startswith(
            self.build_context + "/"
        ):
            raise ValueError("Build Dockerfile must be inside its context")
        if (
            self.started_at is not None
            and self.completed_at is not None
            and self.completed_at < self.started_at
        ):
            raise ValueError("Build execution completion cannot predate its start")
        for timestamp in (self.started_at, self.completed_at):
            if timestamp is not None and (
                timestamp.tzinfo is None or timestamp.utcoffset() is None
            ):
                raise ValueError("Build execution timestamps must include a timezone")
        return self


class ImageBuildExecutionResultMessage(BaseModel):
    """Bounded provider observation for Backend to apply to an accepted build."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    build_id: UUID
    project_id: UUID
    generation: int = Field(ge=1)
    expected_version: int = Field(ge=0)
    attempt: int = Field(ge=1)
    outcome: Literal["succeeded", "failed"]
    started_at: datetime
    completed_at: datetime
    external_workflow_run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    image_registry: str | None = Field(default=None, min_length=1, max_length=255)
    image_repository: str | None = Field(default=None, min_length=1, max_length=512)
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    failure_code: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,79}$")
    build_log: str | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def valid_result(self) -> Self:
        for timestamp in (self.started_at, self.completed_at):
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("Build result timestamps must include a timezone")
        if self.completed_at < self.started_at:
            raise ValueError("Build result completion cannot predate execution start")
        if self.outcome == "succeeded":
            if (
                self.image_registry is None
                or self.image_repository is None
                or self.image_digest is None
                or self.failure_code is not None
            ):
                raise ValueError("Successful build result requires an immutable artifact")
        elif (
            self.failure_code is None
            or self.image_registry is not None
            or self.image_repository is not None
            or self.image_digest is not None
        ):
            raise ValueError("Failed build result requires only a safe failure code")
        if self.build_log is not None and len(self.build_log.encode("utf-8")) > 65_536:
            raise ValueError("Build result log exceeds the transfer limit")
        return self


def image_build_execution_result(result: ImageBuildExecutionResultMessage) -> ExecutionMessage:
    return ExecutionMessage(
        topic=IMAGE_BUILD_RESULT_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:image-build-result:{result.build_id}:{result.generation}:"
            f"{result.attempt}:{result.expected_version}",
        ),
        payload={"result": result.model_dump_json()},
    )


class ProductionDeploymentCompletedResultMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    deployment_id: UUID
    environment_id: UUID
    generation: int = Field(ge=1)
    completed_at: datetime

    @field_validator("completed_at")
    @classmethod
    def timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Result timestamp must include a timezone")
        return value


def production_deployment_completed(
    *,
    project_id: UUID,
    deployment_id: UUID,
    environment_id: UUID,
    generation: int,
    completed_at: datetime,
) -> ExecutionMessage:
    return ExecutionMessage(
        topic=PRODUCTION_DEPLOYMENT_COMPLETED_RESULT_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:production-deployment-completed:{deployment_id}:{generation}",
        ),
        payload={
            "project_id": str(project_id),
            "deployment_id": str(deployment_id),
            "environment_id": str(environment_id),
            "generation": generation,
            "completed_at": completed_at.isoformat(),
        },
    )


def image_build(build_id: UUID, generation: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=IMAGE_BUILD_TOPIC,
        message_id=uuid5(NAMESPACE_URL, f"developers-hub:build:{build_id}:{generation}"),
        payload={"build_id": str(build_id), "generation": generation},
    )


def image_build_retry(build_id: UUID, generation: int, attempt: int) -> ExecutionMessage:
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError("Build retry attempt must be a positive integer")
    return ExecutionMessage(
        topic=IMAGE_BUILD_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"ownlayer:image-build-retry:{build_id}:{generation}:{attempt}",
        ),
        payload={"build_id": str(build_id), "generation": generation, "attempt": attempt},
    )


def workflow_image_build(
    build_id: UUID,
    generation: int,
    *,
    version: int | None = None,
    attempt: int | None = None,
) -> ExecutionMessage:
    message_id = (
        uuid5(
            NAMESPACE_URL,
            f"ownlayer:customer-build-observation:{build_id}:{generation}:{attempt}",
        )
        if attempt is not None
        else uuid5(
            NAMESPACE_URL,
            f"developers-hub:customer-build-observation:{build_id}:{generation}:{version}",
        )
        if version is not None
        else uuid5(NAMESPACE_URL, f"developers-hub:build:{build_id}:{generation}")
    )
    payload: dict[str, object] = {"build_id": str(build_id), "generation": generation}
    if version is not None:
        payload["version"] = version
    if attempt is not None:
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            raise ValueError("Build observation attempt must be a positive integer")
        payload["attempt"] = attempt
    return ExecutionMessage(IMAGE_BUILD_WORKFLOW_TOPIC, message_id, payload)


def cancel_workflow_image_build(build_id: UUID, generation: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=IMAGE_BUILD_CANCEL_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL, f"developers-hub:customer-build-cancel:{build_id}:{generation}"
        ),
        payload={"build_id": str(build_id), "generation": generation},
    )


def application_deploy(deployment_id: UUID, generation: int) -> ExecutionMessage:
    return ExecutionMessage(
        topic=APPLICATION_DEPLOY_TOPIC,
        message_id=uuid5(NAMESPACE_URL, f"developers-hub:deployment:{deployment_id}:{generation}"),
        payload={"deployment_id": str(deployment_id), "generation": generation},
    )


def workflow_application_deploy(
    deployment_id: UUID, generation: int, *, version: int | None = None
) -> ExecutionMessage:
    message_id = (
        uuid5(
            NAMESPACE_URL,
            f"developers-hub:customer-deployment-observation:{deployment_id}:{generation}:{version}",
        )
        if version is not None
        else uuid5(NAMESPACE_URL, f"developers-hub:deployment:{deployment_id}:{generation}")
    )
    payload: dict[str, object] = {
        "deployment_id": str(deployment_id),
        "generation": generation,
    }
    if version is not None:
        payload["version"] = version
    return ExecutionMessage(APPLICATION_DEPLOY_WORKFLOW_TOPIC, message_id, payload)


def preview_deploy(project_id: UUID, environment_id: UUID, build_id: UUID) -> ExecutionMessage:
    return ExecutionMessage(
        topic=PREVIEW_DEPLOY_TOPIC,
        message_id=uuid5(
            NAMESPACE_URL,
            f"developers-hub:preview-deployment:{environment_id}:{build_id}",
        ),
        payload={
            "project_id": str(project_id),
            "environment_id": str(environment_id),
            "build_id": str(build_id),
        },
    )


def cleanup_pull_request_preview(
    provider_repository_id: str, pull_request_number: int, delivery_id: UUID
) -> ExecutionMessage:
    return ExecutionMessage(
        topic=PREVIEW_CLEANUP_TOPIC,
        message_id=delivery_id,
        payload={
            "provider_repository_id": provider_repository_id,
            "pull_request_number": pull_request_number,
        },
    )
