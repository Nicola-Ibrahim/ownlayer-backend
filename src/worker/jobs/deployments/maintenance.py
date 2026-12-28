"""Application use cases for durable temporary environment cleanup."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.shared.errors import HubApplicationError
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.contracts import GitHubPullRequestReader


class EnvironmentCleanupBatch(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    requested: int
    skipped: int


class ExpireEnvironmentInstancesJob:
    """Turn an expiry batch into persisted, durable cleanup operations."""

    def __init__(
        self,
        execution: PreviewCleanupExecution,
    ) -> None:
        self._execution = execution

    async def execute(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> EnvironmentCleanupBatch:
        expired = await self._execution.expired_instances(now=now, limit=limit)
        requested = 0
        skipped = 0
        for project_id, instance_id in expired:
            try:
                await self._execution.request_cleanup(
                    project_id=project_id, environment_id=instance_id
                )
            except HubApplicationError as error:
                if error.code == "build_already_started":
                    skipped += 1
                    continue
                raise
            requested += 1
        return EnvironmentCleanupBatch(requested=requested, skipped=skipped)


class CleanupPullRequestPreviewsJob:
    """Request cleanup for previews associated with a verified closed pull request."""

    def __init__(
        self,
        execution: PreviewCleanupExecution,
    ) -> None:
        self._execution = execution

    async def execute(
        self, *, provider_repository_id: str, pull_request_number: int
    ) -> EnvironmentCleanupBatch:
        instances = await self._execution.pull_request_preview_instances(
            provider_repository_id=provider_repository_id,
            pull_request_number=pull_request_number,
        )
        requested = 0
        skipped = 0
        for instance in instances:
            try:
                await self._execution.request_cleanup(
                    project_id=instance.project_id,
                    environment_id=instance.environment_id,
                )
            except HubApplicationError as error:
                if error.code == "build_already_started":
                    skipped += 1
                    continue
                raise
            requested += 1
        return EnvironmentCleanupBatch(requested=requested, skipped=skipped)


@dataclass(frozen=True, slots=True)
class PreviewCleanupCandidate:
    environment_id: UUID
    project_id: UUID
    pull_request_number: int | None
    installation: GitHubInstallation | None
    repository_slug: str | None


@dataclass(frozen=True, slots=True)
class EnvironmentCleanupCandidate:
    environment_id: UUID
    project_id: UUID


class PreviewCleanupExecution(ABC):
    """Persistence operations used around external pull request inspection."""

    @abstractmethod
    async def list_candidates(
        self, *, after: UUID | None, limit: int
    ) -> tuple[PreviewCleanupCandidate, ...]: ...

    @abstractmethod
    async def expired_instances(
        self, *, now: datetime | None, limit: int
    ) -> tuple[tuple[UUID, UUID], ...]: ...

    @abstractmethod
    async def pull_request_preview_instances(
        self, *, provider_repository_id: str, pull_request_number: int
    ) -> tuple[EnvironmentCleanupCandidate, ...]: ...

    @abstractmethod
    async def request_cleanup(self, *, project_id: UUID, environment_id: UUID) -> None: ...


class SweepClosedPullRequestPreviewsJob:
    """Inspect GitHub outside DB transactions and request cleanup in short transactions."""

    def __init__(
        self,
        execution: PreviewCleanupExecution,
        github: GitHubPullRequestReader,
    ) -> None:
        self._execution = execution
        self._github = github

    async def execute(self, *, limit: int = 100) -> EnvironmentCleanupBatch:
        after = None
        requested = 0
        skipped = 0
        while True:
            candidates = await self._execution.list_candidates(after=after, limit=limit)
            if not candidates:
                return EnvironmentCleanupBatch(requested=requested, skipped=skipped)
            after = candidates[-1].environment_id
            for candidate in candidates:
                if (
                    candidate.installation is None
                    or candidate.repository_slug is None
                    or candidate.pull_request_number is None
                ):
                    skipped += 1
                    continue
                try:
                    pull_request = await self._github.get_pull_request(
                        candidate.installation,
                        candidate.repository_slug,
                        candidate.pull_request_number,
                    )
                except HubApplicationError:
                    skipped += 1
                    continue
                if pull_request.state != "closed":
                    continue
                try:
                    await self._execution.request_cleanup(
                        project_id=candidate.project_id,
                        environment_id=candidate.environment_id,
                    )
                except HubApplicationError as error:
                    if error.code == "build_already_started":
                        skipped += 1
                        continue
                    raise
                requested += 1
