"""HTTP models for connected repositories and repository access."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from api.core.schemas import Contract


class PullRequestView(Contract):
    number: int
    title: str
    state: Literal["open", "closed"]
    head_branch: str
    head_commit_sha: str
    web_url: str
    created_at: datetime
    updated_at: datetime


class BranchView(Contract):
    name: str
    commit_sha: str


class SourceRevisionView(Contract):
    requested_ref: str
    commit_sha: str


class ConnectRepositoryRequest(Contract):
    connector_id: UUID
    provider_repository_id: str = Field(min_length=1, max_length=255)


class CreatePrivateRepositoryRequest(Contract):
    connector_id: UUID
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    description: str | None = Field(default=None, max_length=350)


class RepositoryAccessRequest(Contract):
    role: Literal["editor", "viewer"]


class RepositoryView(Contract):
    id: UUID
    project_id: UUID
    connector_id: UUID
    provider: str
    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    connected: bool


class AvailableRepositoryView(Contract):
    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    private: bool


class RepositoryMemberView(Contract):
    user_id: UUID
    role: str


class RepositoryPage(Contract):
    items: list[RepositoryView]
    next_cursor: str | None


class RepositoryMemberPage(Contract):
    items: list[RepositoryMemberView]
    next_cursor: str | None


class AvailableRepositoryPage(Contract):
    items: list[AvailableRepositoryView]
    next_cursor: str | None


class BranchPage(Contract):
    items: list[BranchView]
    next_cursor: str | None


class PullRequestPage(Contract):
    items: list[PullRequestView]
    next_cursor: str | None
