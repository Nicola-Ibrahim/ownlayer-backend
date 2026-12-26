"""Environment-instance monitoring response models."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from api.core.schemas import Contract
from hub.domain.delivery.build import BuildStatus
from hub.domain.environments.instance import EnvironmentInstanceStatus


class EnvironmentInstanceView(Contract):
    id: UUID
    project_id: UUID
    definition_id: UUID
    owner_id: UUID
    source_repository_id: UUID | None
    source_revision: str | None
    build_id: UUID | None
    build_ready: bool
    pull_request_number: int | None
    database_version: str | None
    resource_ids: tuple[UUID, ...]
    deployment_ids: tuple[UUID, ...]
    status: EnvironmentInstanceStatus
    generation: int
    created_at: datetime
    expires_at: datetime
    completed_at: datetime | None
    cleanup_requested_at: datetime | None
    failure_code: str | None


class EnvironmentInstancePage(Contract):
    items: list[EnvironmentInstanceView]
    next_cursor: str | None = None


class EnvironmentCleanupRequestedView(Contract):
    environment_id: UUID
    status: EnvironmentInstanceStatus
    generation: int
    status_url: str
    events_url: str


class PreviewDeploymentVariableRequest(Contract):
    name: str = Field(pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")
    public_value: str = Field(max_length=4096, repr=False)

    @model_validator(mode="after")
    def reject_control_characters(self) -> "PreviewDeploymentVariableRequest":
        if any(ord(character) < 32 or ord(character) == 127 for character in self.public_value):
            raise ValueError("Public environment values cannot contain control characters")
        return self


class PreviewDeploymentRequest(Contract):
    target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    service_name: str = Field(min_length=1, max_length=63)
    port: int = Field(ge=1, le=65535)
    health_check_path: str = Field(min_length=1, max_length=1024)
    health_check_timeout_seconds: int = Field(default=5, ge=1, le=120)
    cpu_millis: int = Field(gt=0)
    memory_bytes: int = Field(gt=0)
    environment: tuple[PreviewDeploymentVariableRequest, ...] = ()

    @model_validator(mode="after")
    def require_unique_environment_names(self) -> "PreviewDeploymentRequest":
        if len({item.name for item in self.environment}) != len(self.environment):
            raise ValueError("Deployment environment variable names must be unique")
        return self


class PreviewEnvironmentRequest(Contract):
    repository_id: UUID
    environment_definition_id: UUID
    pull_request_number: int = Field(gt=0)
    request_id: UUID
    build_target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    dockerfile_path: str = Field(default="Dockerfile", min_length=1, max_length=255)
    build_context: str = Field(default=".", min_length=1, max_length=255)
    architecture: Literal["linux_amd64", "linux_arm64"] = "linux_amd64"
    database_version: str | None = Field(default=None, pattern=r"^[0-9]{1,3}(?:\.[0-9]{1,3})?$")
    deployment: PreviewDeploymentRequest | None = None


class PreviewEnvironmentAcceptedView(Contract):
    environment_id: UUID
    build_id: UUID
    pull_request_number: int
    source_commit_sha: str
    build_status: BuildStatus
    build_generation: int
    status: EnvironmentInstanceStatus
    expires_at: datetime
    status_url: str
    events_url: str
