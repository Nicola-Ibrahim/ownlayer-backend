"""Private GitHub authorization inputs for accepted Worker executions."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class GitHubRepositoryExecutionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    repository_id: UUID


class GitHubDeploymentExecutionRequest(GitHubRepositoryExecutionRequest):
    environment_id: UUID


class GitHubRepositoryExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    slug: str = Field(min_length=3, max_length=201)
    default_branch: str = Field(min_length=1, max_length=255)
    installation_id: int = Field(ge=1)


class GitHubDeploymentEnvironmentContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    environment_id: UUID
    name: Literal["development", "production"]
    domain: str = Field(min_length=1, max_length=253)


class GitHubDeploymentExecutionContext(GitHubRepositoryExecutionContext):
    environment: GitHubDeploymentEnvironmentContext
    configuration_commit_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
