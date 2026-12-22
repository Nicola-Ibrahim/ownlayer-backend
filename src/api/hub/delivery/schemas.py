"""Public provider delivery views and workflow dispatch payload."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from api.core.schemas import Contract


class WorkflowView(Contract):
    id: str
    name: str
    path: str
    state: str
    html_url: str


class BuildRequest(Contract):
    repository_id: UUID
    service_id: UUID | None = None
    source_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    dockerfile_path: str = Field(default="Dockerfile", min_length=1, max_length=255)
    build_context: str = Field(default=".", min_length=1, max_length=255)
    architecture: Literal["linux_amd64", "linux_arm64"] = "linux_amd64"


class BuildAcceptedView(Contract):
    build_id: UUID
    project_id: UUID
    repository_id: UUID
    source_commit_sha: str
    status: Literal["queued"]
    execution_strategy: Literal["hub_managed", "customer_github_actions"]
    generation: int
    service_id: UUID | None = None
    service_configuration_revision: int | None = None
    status_url: str
    events_url: str


class BuildActionView(Contract):
    build_id: UUID
    status: Literal["queued", "cancelled"]
    generation: int
    status_url: str
    events_url: str


class BuildLogsView(Contract):
    build_id: UUID
    generation: int
    content: str = Field(max_length=65_536, repr=False)


class DeploymentDeletionView(Contract):
    deployment_id: UUID
    status: Literal["deleting", "deleted"]
    generation: int
    status_url: str
    events_url: str


class PreviewDeploymentRequest(Contract):
    kind: Literal["preview"]
    repository_id: UUID
    build_id: UUID
    environment_id: UUID
    target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    service_name: str = Field(min_length=1, max_length=63)
    port: int = Field(ge=1, le=65535)
    health_check_path: str = Field(min_length=1, max_length=1024)
    health_check_timeout_seconds: int = Field(default=5, ge=1, le=120)
    cpu_millis: int = Field(gt=0)
    memory_bytes: int = Field(gt=0)
    environment: tuple["DeploymentEnvironmentVariable", ...] = ()


class PersistentDeploymentRequest(Contract):
    kind: Literal["persistent"]
    repository_id: UUID
    service_id: UUID
    build_id: UUID
    environment_id: UUID


class DeploymentEnvironmentVariable(Contract):
    name: str = Field(pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")
    public_value: str = Field(max_length=4096, repr=False)

    @model_validator(mode="after")
    def reject_control_characters(self) -> "DeploymentEnvironmentVariable":
        if any(ord(character) < 32 or ord(character) == 127 for character in self.public_value):
            raise ValueError("Public environment values cannot contain control characters")
        return self


class PromoteDeploymentRequest(Contract):
    production_environment_id: UUID


class DeploymentAcceptedView(Contract):
    deployment_id: UUID
    environment_id: UUID
    build_id: UUID
    status: Literal["requested"]
    generation: int
    status_url: str
    events_url: str


class ManagedDeploymentView(Contract):
    id: UUID
    project_id: UUID
    repository_id: UUID
    environment_id: UUID
    build_id: UUID
    source_commit_sha: str
    status: Literal[
        "requested",
        "deploying",
        "verifying",
        "ready",
        "failed",
        "cancelled",
        "deleting",
        "deleted",
    ]
    generation: int
    attempts: int
    created_at: datetime
    started_at: datetime | None
    ready_at: datetime | None
    completed_at: datetime | None
    endpoint: str | None
    failure_code: str | None


class DeploymentLogsView(Contract):
    deployment_id: UUID
    generation: int
    content: str = Field(max_length=65_536, repr=False)


class BuildView(Contract):
    id: UUID
    project_id: UUID
    repository_id: UUID
    source_commit_sha: str
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    execution_strategy: Literal["hub_managed", "customer_github_actions"]
    external_workflow_run_id: str | None
    external_cancellation_pending: bool
    generation: int
    attempts: int
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    failure_code: str | None
    artifact_digest: str | None
    service_id: UUID | None = None
    service_configuration_revision: int | None = None


class WorkflowRunView(Contract):
    id: str
    workflow_id: str
    workflow_name: str
    display_title: str | None = None
    operation_id: UUID | None = None
    build_id: UUID | None = None
    status: str
    conclusion: str | None
    event: str
    branch: str
    commit_sha: str
    web_url: str
    created_at: datetime
    updated_at: datetime


class DeploymentView(Contract):
    id: str
    environment: str
    state: str
    ref: str
    commit_sha: str
    web_url: str | None
    created_at: datetime
    updated_at: datetime
    developers_hub: "GitHubDeploymentReferenceView | None" = None


class GitHubDeploymentReferenceView(Contract):
    operation_id: UUID
    build_id: UUID
    workflow_run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    source_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    configuration_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")


class WorkflowDispatchRequest(Contract):
    branch: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9._/-]+$")
    inputs: dict[str, str] = Field(default_factory=dict, max_length=20)


class WorkflowLogView(Contract):
    name: str
    content: str


class WorkflowActionAccepted(Contract):
    repository_id: UUID
    accepted: bool = True
