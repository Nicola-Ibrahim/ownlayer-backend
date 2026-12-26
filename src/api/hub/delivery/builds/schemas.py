"""HTTP request and response models for builds."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from api.core.schemas import Contract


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
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    execution_strategy: Literal["hub_managed", "customer_github_actions"]
    generation: int
    service_id: UUID | None = None
    service_configuration_revision: int | None = None
    status_url: str
    events_url: str
    replayed: bool = False


class BuildActionView(Contract):
    build_id: UUID
    status: Literal["queued", "cancelled"]
    generation: int
    status_url: str
    events_url: str
    replayed: bool = False


class BuildLogsView(Contract):
    build_id: UUID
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


class BuildPage(Contract):
    items: list[BuildView]
    next_cursor: str | None
