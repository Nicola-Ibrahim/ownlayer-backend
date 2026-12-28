"""GitHub provider data owned by the worker process."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.domain.delivery.source_revision import SourceRevision
from worker.jobs.source_control.contracts import GitHubInstallation

MAX_SOURCE_IMPORT_CONTENT_BYTES = 50_000_000


@dataclass(frozen=True, slots=True)
class GitHubSourceArchive:
    source_revision: SourceRevision
    content: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.source_revision, SourceRevision) or not isinstance(
            self.content, bytes
        ):
            raise ValueError("GitHub source archive must contain a revision and immutable bytes.")


@dataclass(frozen=True, slots=True)
class SourceArchiveContent:
    path: str
    content: bytes = field(repr=False)
    executable: bool = False


class GitHubRepository(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    private: bool
    description: str | None = None


class GitHubCommit(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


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
class GitHubEnvironmentSecret:
    name: str
    value: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.name, str)
            or not self.name.isascii()
            or not self.name.replace("_", "A").isalnum()
            or not self.name[0:1].isalpha()
            or self.name.upper() != self.name
            or len(self.name) > 100
            or not isinstance(self.value, str)
            or not self.value
            or "\x00" in self.value
        ):
            raise ValueError("GitHub environment secret is invalid.")


@dataclass(frozen=True, slots=True)
class GitHubDeploymentEnvironment:
    name: Literal["development", "production"]
    secrets: tuple[GitHubEnvironmentSecret, ...] = field(repr=False)
    required_reviewer_ids: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if (
            self.name not in {"development", "production"}
            or not isinstance(self.secrets, tuple)
            or not self.secrets
            or any(not isinstance(item, GitHubEnvironmentSecret) for item in self.secrets)
            or len({item.name for item in self.secrets}) != len(self.secrets)
            or not isinstance(self.required_reviewer_ids, tuple)
            or len(self.required_reviewer_ids) > 6
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value < 1
                for value in self.required_reviewer_ids
            )
            or len(set(self.required_reviewer_ids)) != len(self.required_reviewer_ids)
            or (self.name == "production" and not self.required_reviewer_ids)
        ):
            raise ValueError("GitHub deployment environment configuration is invalid.")


class GitHubRepositoryPublisher(Protocol):
    async def create_private_repository(
        self,
        credential: GitHubInstallation,
        account: str,
        name: str,
        description: str | None,
        *,
        operation_id: UUID,
    ) -> GitHubRepository: ...

    async def import_private_repository(
        self,
        credential: GitHubInstallation,
        *,
        account: str,
        name: str,
        description: str | None,
        import_id: UUID,
        archive_sha256: str,
        files: tuple[SourceArchiveContent, ...],
    ) -> GitHubRepository: ...


class GitHubWriteAuthorization(Protocol):
    async def has_repository_write_access(
        self,
        installation: GitHubInstallation,
        repository: str,
        user_id: int,
        username: str,
    ) -> bool: ...


class GitHubConfigurationPublisher(Protocol):
    async def create_configuration_pull_request(
        self,
        credential: GitHubInstallation,
        *,
        repository: str,
        default_branch: str,
        branch: str,
        title: str,
        body: str,
        files: tuple[SourceArchiveContent, ...],
    ) -> GitHubPullRequest: ...


class GitHubSourceProvider(Protocol):
    async def resolve_commit(
        self, credential: GitHubInstallation, repository: str, ref: str
    ) -> GitHubCommit: ...

    async def get_source_archive(
        self, credential: GitHubInstallation, repository: str, revision: SourceRevision
    ) -> GitHubSourceArchive: ...


class GitHubWorkflowProvider(Protocol):
    async def list_workflows(
        self, credential: GitHubInstallation, repository: str
    ) -> tuple[GitHubWorkflow, ...]: ...

    async def list_workflow_runs(
        self, credential: GitHubInstallation, repository: str, workflow_id: str | None
    ) -> tuple[GitHubWorkflowRun, ...]: ...

    async def get_workflow_run(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> GitHubWorkflowRun: ...

    async def trigger_workflow(
        self,
        credential: GitHubInstallation,
        repository: str,
        workflow_id: str,
        branch: str,
        inputs: dict[str, str],
    ) -> str | None: ...

    async def cancel_workflow(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> None: ...


class GitHubDeploymentProvider(Protocol):
    async def list_deployments(
        self, credential: GitHubInstallation, repository: str
    ) -> tuple[GitHubDeployment, ...]: ...

    async def get_deployment(
        self, credential: GitHubInstallation, repository: str, deployment_id: str
    ) -> GitHubDeployment: ...

    async def configure_deployment_environment(
        self,
        credential: GitHubInstallation,
        repository: str,
        environment: GitHubDeploymentEnvironment,
    ) -> None: ...

    async def delete_deployment_environment_secret(
        self,
        credential: GitHubInstallation,
        repository: str,
        environment: str,
        secret_name: str,
    ) -> None: ...


class GitHubPullRequestReader(Protocol):
    async def get_pull_request(
        self, credential: GitHubInstallation, repository: str, number: int
    ) -> GitHubPullRequest: ...
