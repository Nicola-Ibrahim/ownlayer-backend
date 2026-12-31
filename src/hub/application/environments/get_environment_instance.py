"""Read one project-scoped environment instance."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.environments.instance import EnvironmentInstanceStatus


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
