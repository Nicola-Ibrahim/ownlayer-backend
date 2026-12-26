"""Read and inspect external GitHub Actions workflows and runs."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import (
    GitHubDeliveryProvider,
    SourceControlQueries,
)
from hub.application.shared.external_execution import ExternalCall
from hub.application.source_control.repositories.queries import (
    get_repository_provider_access,
)
from shared.mediator import AuthorizationMetadata, Query, external_query_handler


class WorkflowResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: str
    name: str
    path: str
    state: str
    html_url: str


class ListWorkflowsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[WorkflowResult, ...]
    has_more: bool


class ListWorkflowsQuery(BaseModel, Query[ListWorkflowsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.workflows.list", resource="workflow"
    )

    project_id: UUID
    repository_id: UUID
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


@external_query_handler(ListWorkflowsQuery)
class ListWorkflowsHandler:
    def __init__(self, integrations: SourceControlQueries, github: GitHubDeliveryProvider) -> None:
        self.integrations, self.github = integrations, github

    async def prepare_external(
        self, query: ListWorkflowsQuery
    ) -> ExternalCall[ListWorkflowsResult]:
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> ListWorkflowsResult:
            rows = await github.list_workflows(
                access.installation,
                access.slug,
                offset=query.offset,
                limit=query.limit + 1,
            )
            return ListWorkflowsResult(
                items=tuple(
                    WorkflowResult(
                        id=row.id,
                        name=row.name,
                        path=row.path,
                        state=row.state,
                        html_url=row.html_url,
                    )
                    for row in rows[: query.limit]
                ),
                has_more=len(rows) > query.limit,
            )

        return ExternalCall(invoke)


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


@external_query_handler(ListWorkflowRunsQuery)
class ListWorkflowRunsHandler:
    def __init__(self, integrations: SourceControlQueries, github: GitHubDeliveryProvider) -> None:
        self.integrations, self.github = integrations, github

    async def prepare_external(
        self, query: ListWorkflowRunsQuery
    ) -> ExternalCall[ListWorkflowRunsResult]:
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> ListWorkflowRunsResult:
            rows = await github.list_workflow_runs(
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

        return ExternalCall(invoke)


class GetWorkflowRunQuery(BaseModel, Query[WorkflowRunResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.workflow_runs.get", resource="workflow"
    )

    project_id: UUID
    repository_id: UUID
    run_id: str = Field(pattern=r"^[0-9]{1,20}$")


@external_query_handler(GetWorkflowRunQuery)
class GetWorkflowRunHandler:
    def __init__(
        self,
        integrations: SourceControlQueries,
        github: GitHubDeliveryProvider,
    ) -> None:
        self.integrations, self.github = integrations, github

    async def prepare_external(self, query: GetWorkflowRunQuery) -> ExternalCall[WorkflowRunResult]:
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> WorkflowRunResult:
            row = await github.get_workflow_run(access.installation, access.slug, query.run_id)
            return WorkflowRunResult(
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

        return ExternalCall(invoke)


class WorkflowLogResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: str
    content: str


class GetWorkflowLogsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[WorkflowLogResult, ...]


class GetWorkflowLogsQuery(BaseModel, Query[GetWorkflowLogsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.workflow_runs.logs.get", resource="workflow"
    )

    project_id: UUID
    repository_id: UUID
    run_id: str = Field(pattern=r"^[0-9]{1,20}$")


@external_query_handler(GetWorkflowLogsQuery)
class GetWorkflowLogsHandler:
    def __init__(self, integrations: SourceControlQueries, github: GitHubDeliveryProvider) -> None:
        self.integrations, self.github = integrations, github

    async def prepare_external(
        self, query: GetWorkflowLogsQuery
    ) -> ExternalCall[GetWorkflowLogsResult]:
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> GetWorkflowLogsResult:
            logs = await github.get_workflow_logs(access.installation, access.slug, query.run_id)
            return GetWorkflowLogsResult(
                items=tuple(WorkflowLogResult(name=name, content=content) for name, content in logs)
            )

        return ExternalCall(invoke)
