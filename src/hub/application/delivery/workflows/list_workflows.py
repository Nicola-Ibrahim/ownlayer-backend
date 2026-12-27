"""List workflows in an authorized customer repository."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import GitHubRepositoryAccess, GitHubWorkflowReader
from shared.mediator import AuthorizationMetadata, Query, query_handler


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


@query_handler(ListWorkflowsQuery, external_io=True)
class ListWorkflowsHandler:
    def __init__(self, access: GitHubRepositoryAccess, github: GitHubWorkflowReader) -> None:
        self._access = access
        self._github = github

    async def execute(self, query: ListWorkflowsQuery) -> ListWorkflowsResult:
        access = await self._access.get_repository_provider_access(
            project_id=query.project_id, repository_id=query.repository_id
        )
        rows = await self._github.list_workflows(
            access.installation, access.slug, offset=query.offset, limit=query.limit + 1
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
