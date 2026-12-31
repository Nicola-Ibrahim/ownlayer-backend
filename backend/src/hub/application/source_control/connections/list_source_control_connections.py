"""List project-scoped source-control connections."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.source_control import SourceControlQueries


class SourceControlConnectionDetails(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    provider: str
    account: str
    connected_by: UUID
    connected_at: datetime
    connected: bool


class ListSourceControlConnectionsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[SourceControlConnectionDetails, ...]
    has_more: bool


class ListSourceControlConnectionsQuery(BaseModel, Query[ListSourceControlConnectionsResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.connections.list", resource="repository"
    )

    project_id: UUID
    after: tuple[datetime, UUID] | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListSourceControlConnectionsQuery)
class ListSourceControlConnectionsHandler:
    def __init__(self, repository: SourceControlQueries) -> None:
        self.repository = repository

    async def execute(
        self, query: ListSourceControlConnectionsQuery
    ) -> ListSourceControlConnectionsResult:
        return await self.repository.list_source_control_connections(
            project_id=query.project_id,
            after=query.after,
            limit=query.limit,
        )
