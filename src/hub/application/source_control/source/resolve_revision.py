"""Resolve a repository ref to an immutable Git commit revision."""

import re
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import GitHubSourceProvider, SourceControlQueries
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.queries import (
    get_repository_provider_access,
)
from hub.domain.delivery.source_revision import SourceRevision
from shared.mediator import AuthorizationMetadata, Query, query_handler
from shared.mediator.staged import DeferredExecution

_INVALID_GIT_REF = re.compile(r"[ ~^:?*\\\[\]\x00-\x1f\x7f]")


def _validate_ref(ref: str) -> str:
    parts = ref.split("/")
    if (
        not ref
        or len(ref) > 255
        or ref.startswith("/")
        or ref.endswith(("/", "."))
        or ref == "@"
        or ".." in ref
        or "@{" in ref
        or _INVALID_GIT_REF.search(ref)
        or any(not part or part.startswith(".") or part.endswith(".lock") for part in parts)
    ):
        raise HubApplicationError(
            "source_ref_invalid", "Source reference is invalid", kind="invalid"
        )
    return ref


class ResolveSourceRevisionResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    requested_ref: str
    commit_sha: str


class ResolveSourceRevisionQuery(BaseModel, Query[ResolveSourceRevisionResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.source_revisions.resolve", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    ref: str = Field(min_length=1, max_length=255)


@query_handler(ResolveSourceRevisionQuery, staged=True)
class ResolveSourceRevisionHandler:
    def __init__(self, integrations: SourceControlQueries, github: GitHubSourceProvider) -> None:
        self.integrations, self.github = integrations, github

    async def prepare(
        self, query: ResolveSourceRevisionQuery
    ) -> DeferredExecution[ResolveSourceRevisionResult]:
        ref = _validate_ref(query.ref)
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> ResolveSourceRevisionResult:
            commit = await github.resolve_commit(access.installation, access.slug, ref)
            revision = SourceRevision(commit_sha=commit.sha)
            return ResolveSourceRevisionResult(requested_ref=ref, commit_sha=revision.commit_sha)

        return invoke
