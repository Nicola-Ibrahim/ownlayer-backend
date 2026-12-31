"""List project-scoped environment instances."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.environments.get_environment_instance import EnvironmentInstanceResult
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.environments.instance import EnvironmentInstanceStatus


class ListEnvironmentInstancesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[EnvironmentInstanceResult, ...]
    has_more: bool


class ListEnvironmentInstancesQuery(BaseModel, Query[ListEnvironmentInstancesResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="environments.instances.list", resource="project"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    after: UUID | None
    limit: int = Field(ge=1, le=100)
    status: str | None = None


@query_handler(ListEnvironmentInstancesQuery)
class ListEnvironmentInstancesHandler:
    def __init__(self, repository: EnvironmentInstanceRepository) -> None:
        self.repository = repository

    async def execute(self, query: ListEnvironmentInstancesQuery) -> ListEnvironmentInstancesResult:
        try:
            status = EnvironmentInstanceStatus(query.status) if query.status is not None else None
        except ValueError as error:
            raise HubApplicationError(
                "invalid_environment_instance_status",
                "Environment instance status is invalid",
                kind="invalid",
            ) from error
        instances = await self.repository.list(
            project_id=query.project_id,
            after=query.after,
            limit=query.limit + 1,
            status=status,
        )
        return ListEnvironmentInstancesResult(
            items=instances[: query.limit],
            has_more=len(instances) > query.limit,
        )
