"""Read one project-scoped environment instance.."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.environments.instance import EnvironmentInstanceStatus
from shared.mediator import AuthorizationMetadata, Query, query_handler


class EnvironmentInstanceResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    definition_id: UUID
    owner_id: UUID
    source_repository_id: UUID | None
    source_revision: str | None
    build_id: UUID | None
    build_ready: bool
    pull_request_number: int | None
    database_version: str | None
    resource_ids: tuple[UUID, ...]
    deployment_ids: tuple[UUID, ...]
    status: EnvironmentInstanceStatus
    generation: int
    created_at: datetime
    expires_at: datetime
    completed_at: datetime | None
    cleanup_requested_at: datetime | None
    failure_code: str | None


class GetEnvironmentInstanceQuery(BaseModel, Query[EnvironmentInstanceResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="environments.instances.get", resource="project"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    instance_id: UUID


@query_handler(GetEnvironmentInstanceQuery)
class GetEnvironmentInstanceHandler:
    def __init__(self, repository: EnvironmentInstanceRepository) -> None:
        self.repository = repository

    async def execute(self, query: GetEnvironmentInstanceQuery) -> EnvironmentInstanceResult:
        instance = await self.repository.get_result(
            project_id=query.project_id, instance_id=query.instance_id
        )
        if instance is None:
            raise HubApplicationError(
                "environment_instance_not_found",
                "Environment instance was not found",
                kind="not_found",
            )
        return instance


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
