from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.resources import ResourceRepository
from hub.application.resources.get_resource import GetResourceResult
from hub.application.shared.errors import HubApplicationError
from hub.domain.resources.resource import ResourceStatus


class ListResourcesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[GetResourceResult, ...]


class ListResourcesQuery(BaseModel, Query[ListResourcesResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.list", resource="resource"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    after: UUID | None
    limit: int = Field(ge=1, le=100)
    status: str | None = None


@query_handler(ListResourcesQuery)
class ListResourcesHandler:
    def __init__(self, repository: ResourceRepository) -> None:
        self.repository = repository

    async def execute(self, query: ListResourcesQuery) -> ListResourcesResult:
        try:
            status = ResourceStatus(query.status) if query.status is not None else None
        except ValueError as error:
            raise HubApplicationError(
                "invalid_resource_status", "Resource status is invalid", kind="invalid"
            ) from error
        return await self.repository.list_resources(
            query.project_id, query.after, query.limit + 1, status=status
        )
