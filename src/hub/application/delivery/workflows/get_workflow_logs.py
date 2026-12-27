"""Read bounded workflow logs from an authorized customer repository."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import GitHubRepositoryAccess, GitHubWorkflowReader
from shared.mediator import AuthorizationMetadata, Query, query_handler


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


@query_handler(GetWorkflowLogsQuery, external_io=True)
class GetWorkflowLogsHandler:
    def __init__(self, access: GitHubRepositoryAccess, github: GitHubWorkflowReader) -> None:
        self._access = access
        self._github = github

    async def execute(self, query: GetWorkflowLogsQuery) -> GetWorkflowLogsResult:
        access = await self._access.get_repository_provider_access(
            project_id=query.project_id, repository_id=query.repository_id
        )
        logs = await self._github.get_workflow_logs(access.installation, access.slug, query.run_id)
        return GetWorkflowLogsResult(
            items=tuple(WorkflowLogResult(name=name, content=content) for name, content in logs)
        )
