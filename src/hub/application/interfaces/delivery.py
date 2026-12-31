"""Persistence and provider ports plus validated GitHub delivery records."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentCapacity,
)
from hub.domain.delivery.image_build import ImageBuild, ImageBuildCapacity
from hub.domain.resources.capacity import Capacity

if TYPE_CHECKING:
    from hub.application.delivery.deployments.get_application_deployment import (
        GetApplicationDeploymentResult,
    )


class GitHubPullRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    number: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=500)
    state: Literal["open", "closed"]
    head_branch: str = Field(min_length=1, max_length=255)
    head_commit_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    web_url: str = Field(pattern=r"^https://")
    created_at: datetime
    updated_at: datetime


class GitHubPullRequestReviewStatus(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    number: int = Field(gt=0)
    state: Literal["open", "closed"]
    merged: bool
    base_branch: str = Field(min_length=1, max_length=255)
    head_branch: str = Field(min_length=1, max_length=255)
    head_commit_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    approved_review_count: int = Field(ge=0)
    web_url: str = Field(pattern=r"^https://")
    updated_at: datetime


class GitHubCommit(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class GitHubBranch(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class GitHubWorkflow(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: str
    name: str
    path: str
    state: str
    html_url: str


class GitHubWorkflowRun(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: str
    workflow_id: str
    workflow_name: str
    display_title: str | None = None
    operation_id: UUID | None = None
    build_id: UUID | None = None
    deployment_id: UUID | None = None
    status: str
    conclusion: str | None
    event: str
    branch: str
    # GitHub's Actions run head SHA identifies the workflow revision, not the
    # application source SHA passed as a workflow input.
    commit_sha: str
    web_url: str
    created_at: datetime
    updated_at: datetime


class GitHubDeploymentReference(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    operation_id: UUID
    build_id: UUID
    workflow_run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    source_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    configuration_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    configuration_commit_sha: str | None = Field(
        default=None, pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$"
    )
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")


class GitHubExternalDeploymentReference(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    operation_id: UUID
    deployment_id: UUID
    build_id: UUID
    workflow_run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    environment_id: UUID
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    endpoint_url: str = Field(pattern=r"^https://")
    source_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    configuration_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    configuration_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class GitHubDeployment(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: str
    environment: str
    state: str
    ref: str
    commit_sha: str
    web_url: str | None
    created_at: datetime
    updated_at: datetime
    developers_hub: GitHubDeploymentReference | None = None
    customer_deployment: GitHubExternalDeploymentReference | None = None


@dataclass(frozen=True, slots=True)
class ImageBuildRequestAttempt:
    build: ImageBuild
    replayed: bool


@dataclass(frozen=True, slots=True)
class ApplicationDeploymentRequestAttempt:
    deployment: ApplicationDeployment
    replayed: bool
    request_fingerprint: str | None = None


@dataclass(frozen=True, slots=True)
class ImageBuildRetryAttempt:
    generation: int
    replayed: bool


class ImageBuildRepository(ABC):
    @abstractmethod
    async def get_for_execution_context(self, *, build_id: UUID) -> ImageBuild | None: ...

    @abstractmethod
    async def get_logs(
        self, *, project_id: UUID, repository_id: UUID, build_id: UUID
    ) -> str | None: ...

    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def lock_build_capacity(
        self, *, target_id: str, capacity: Capacity
    ) -> ImageBuildCapacity: ...

    @abstractmethod
    async def get(
        self, *, project_id: UUID, repository_id: UUID, build_id: UUID
    ) -> ImageBuild | None: ...

    @abstractmethod
    async def get_in_project(self, *, project_id: UUID, build_id: UUID) -> ImageBuild | None: ...

    @abstractmethod
    async def get_in_project_for_update(
        self, *, project_id: UUID, build_id: UUID
    ) -> ImageBuild | None: ...

    @abstractmethod
    async def list(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[ImageBuild, ...]: ...

    @abstractmethod
    async def add(self, build: ImageBuild) -> None: ...

    @abstractmethod
    async def find_idempotent_request(
        self, *, project_id: UUID, requester_id: UUID, key: str
    ) -> ImageBuildRequestAttempt | None: ...

    @abstractmethod
    async def add_idempotent_request(
        self,
        *,
        build: ImageBuild,
        requester_id: UUID,
        key: str,
    ) -> ImageBuildRequestAttempt: ...

    @abstractmethod
    async def find_retry_request(
        self, *, project_id: UUID, build_id: UUID, requester_id: UUID, key: str
    ) -> ImageBuildRetryAttempt | None: ...

    @abstractmethod
    async def save_retry_request(
        self,
        *,
        build: ImageBuild,
        requester_id: UUID,
        key: str,
    ) -> ImageBuildRetryAttempt | None: ...

    @abstractmethod
    async def save(self, build: ImageBuild) -> bool: ...

    async def save_execution_result(self, build: ImageBuild, *, build_log: str | None) -> bool:
        """Persist a build result; adapters may store its bounded technical log atomically."""
        del build_log
        return await self.save(build)


class ApplicationDeploymentRepository(ABC):
    @abstractmethod
    async def get_result(
        self, *, project_id: UUID, deployment_id: UUID
    ) -> GetApplicationDeploymentResult | None: ...

    @abstractmethod
    async def list_results(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[GetApplicationDeploymentResult, ...]: ...

    @abstractmethod
    async def get_logs(
        self, *, project_id: UUID, repository_id: UUID, deployment_id: UUID
    ) -> str | None: ...

    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def lock_capacity(
        self, *, target_id: str, capacity: Capacity
    ) -> ApplicationDeploymentCapacity: ...

    @abstractmethod
    async def get(
        self, *, project_id: UUID, deployment_id: UUID
    ) -> ApplicationDeployment | None: ...

    @abstractmethod
    async def get_for_execution_context(
        self, *, deployment_id: UUID
    ) -> ApplicationDeployment | None: ...

    @abstractmethod
    async def add(self, deployment: ApplicationDeployment) -> None: ...

    @abstractmethod
    async def find_idempotent_request(
        self, *, project_id: UUID, requester_id: UUID, kind: str, key: str
    ) -> ApplicationDeploymentRequestAttempt | None: ...

    @abstractmethod
    async def add_idempotent_request(
        self,
        *,
        deployment: ApplicationDeployment,
        requester_id: UUID,
        kind: str,
        key: str,
        request_fingerprint: str | None = None,
    ) -> ApplicationDeploymentRequestAttempt: ...

    @abstractmethod
    async def save(self, deployment: ApplicationDeployment) -> bool: ...

    async def save_execution_result(
        self, deployment: ApplicationDeployment, *, log_content: str | None
    ) -> bool:
        return await self.save(deployment)
