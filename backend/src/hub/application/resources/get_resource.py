from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.resources import ResourceRepository
from hub.application.shared.errors import resource_not_found


class ResourceOperationReference(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    status: str
    id: UUID


class GetResourceResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    environment_id: UUID | None
    owner_id: UUID
    display_name: str
    template_id: str
    target_id: str
    size_id: str
    desired_state: str
    status: str
    revision: int
    created_at: datetime
    expires_at: datetime
    failure_code: str | None
    current_operation: ResourceOperationReference | None = None


class GetResourceQuery(BaseModel, Query[GetResourceResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.get", resource="resource"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    resource_id: UUID


@query_handler(GetResourceQuery)
class GetResourceHandler:
    def __init__(self, repository: ResourceRepository) -> None:
        self.repository = repository

    async def execute(self, query: GetResourceQuery) -> GetResourceResult:
        result = await self.repository.find_resource(query.resource_id, project_id=query.project_id)
        if result is None:
            raise resource_not_found()
        return result
