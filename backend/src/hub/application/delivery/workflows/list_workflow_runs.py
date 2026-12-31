"""List workflow runs in an authorized customer repository."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.source_control import GitHubWorkflowReader, SourceControlQueries
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)


class WorkflowRunResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: str
    workflow_id: str
    workflow_name: str
    display_title: str | None = None
    operation_id: UUID | None = None
    build_id: UUID | None = None
    status: str
    conclusion: str | None
    event: str
    branch: str
    commit_sha: str
    web_url: str
    created_at: datetime
    updated_at: datetime


class ListWorkflowRunsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[WorkflowRunResult, ...]
    has_more: bool


class ListWorkflowRunsQuery(BaseModel, Query[ListWorkflowRunsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.workflow_runs.list", resource="workflow"
    )

    project_id: UUID
    repository_id: UUID
    workflow_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListWorkflowRunsQuery)
class ListWorkflowRunsHandler:
    def __init__(self, queries: SourceControlQueries, github: GitHubWorkflowReader) -> None:
        self._queries = queries
        self._github = github

    async def execute(self, query: ListWorkflowRunsQuery) -> ListWorkflowRunsResult:
        access = await get_repository_provider_access(
            self._queries, project_id=query.project_id, repository_id=query.repository_id
        )
        rows = await self._github.list_workflow_runs(
            access.installation,
            access.slug,
            query.workflow_id,
            offset=query.offset,
            limit=query.limit + 1,
        )
        return ListWorkflowRunsResult(
            items=tuple(
                WorkflowRunResult(
                    id=row.id,
                    workflow_id=row.workflow_id,
                    workflow_name=row.workflow_name,
                    display_title=row.display_title,
                    operation_id=row.operation_id,
                    build_id=row.build_id,
                    status=row.status,
                    conclusion=row.conclusion,
                    event=row.event,
                    branch=row.branch,
                    commit_sha=row.commit_sha,
                    web_url=row.web_url,
                    created_at=row.created_at,
                    updated_at=row.updated_at,
                )
                for row in rows[: query.limit]
            ),
            has_more=len(rows) > query.limit,
        )
