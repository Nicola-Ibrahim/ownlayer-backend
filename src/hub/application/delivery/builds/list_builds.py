"""List project and repository scoped builds."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.delivery import BuildRepository
from hub.domain.delivery.build import BuildExecutionStrategy, BuildStatus
from shared.mediator import AuthorizationMetadata, Query, query_handler


class ListedBuildResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    repository_id: UUID
    source_commit_sha: str
    status: BuildStatus
    execution_strategy: BuildExecutionStrategy
    external_workflow_run_id: str | None
    external_cancellation_pending: bool
    generation: int
    attempts: int
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    failure_code: str | None
    artifact_digest: str | None
    service_id: UUID | None
    service_configuration_revision: int | None


class ListBuildsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[ListedBuildResult, ...]
    has_more: bool


class ListBuildsQuery(BaseModel, Query[ListBuildsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.builds.list", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    limit: int = Field(default=50, ge=1, le=100)
    after: tuple[datetime, UUID] | None = None


@query_handler(ListBuildsQuery)
class ListBuildsHandler:
    def __init__(self, repository: BuildRepository) -> None:
        self._repository = repository

    async def execute(self, query: ListBuildsQuery) -> ListBuildsResult:
        builds = await self._repository.list(
            project_id=query.project_id,
            repository_id=query.repository_id,
            after=query.after,
            limit=query.limit + 1,
        )
        return ListBuildsResult(
            items=tuple(
                ListedBuildResult(
                    id=build.id,
                    project_id=build.project_id,
                    repository_id=build.repository_id,
                    source_commit_sha=build.source_revision.commit_sha,
                    status=build.status,
                    execution_strategy=build.execution_strategy,
                    external_workflow_run_id=build.external_workflow_run_id,
                    external_cancellation_pending=(
                        build.status is BuildStatus.CANCELLED
                        and build.execution_strategy
                        is BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                        and build.started_at is not None
                        and build.external_cancel_confirmed_at is None
                    ),
                    generation=build.generation,
                    attempts=build.attempts,
                    created_at=build.created_at,
                    started_at=build.started_at,
                    completed_at=build.completed_at,
                    failure_code=build.failure_code,
                    artifact_digest=build.artifact.digest if build.artifact is not None else None,
                    service_id=build.service_id,
                    service_configuration_revision=build.service_configuration_revision,
                )
                for build in builds[: query.limit]
            ),
            has_more=len(builds) > query.limit,
        )
