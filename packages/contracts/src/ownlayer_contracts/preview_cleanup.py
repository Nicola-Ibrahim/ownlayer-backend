"""Private execution context for Worker pull request preview cleanup."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PreviewCleanupCandidatesRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    after: UUID | None = None
    limit: int = Field(ge=1, le=500)


class PreviewCleanupCandidateContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    environment_id: UUID
    project_id: UUID
    pull_request_number: int | None = Field(default=None, ge=1)
    repository_slug: str | None = Field(default=None, min_length=3, max_length=201)
    installation_id: int | None = Field(default=None, ge=1)


class PreviewCleanupCandidates(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[PreviewCleanupCandidateContext, ...]


class PullRequestPreviewCleanupRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    provider_repository_id: str = Field(pattern=r"^[0-9]{1,20}$")
    pull_request_number: int = Field(ge=1)


class PullRequestPreviewCleanupCandidates(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[PreviewCleanupCandidateContext, ...]
