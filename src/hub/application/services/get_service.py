"""Read a service scoped to its project."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.services import ServiceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.specification import DeploymentSpecification


class GetServiceReleaseResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    environment_id: UUID
    deployment_id: UUID
    activated_at: datetime


class GetServiceResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    service_id: UUID
    project_id: UUID
    source_repository_id: UUID
    configuration_revision: int
    specification: DeploymentSpecification
    active_releases: tuple[GetServiceReleaseResult, ...] = ()


class GetServiceQuery(BaseModel, Query[GetServiceResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="services.get", resource="service"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    project_id: UUID
    service_id: UUID


@query_handler(GetServiceQuery)
class GetServiceHandler:
    def __init__(self, services: ServiceRepository) -> None:
        self._services = services

    async def execute(self, query: GetServiceQuery) -> GetServiceResult:
        service = await self._services.get(
            project_id=query.project_id,
            service_id=query.service_id,
        )
        if service is None:
            raise HubApplicationError("service_not_found", "Service not found", kind="not_found")
        active_releases = await self._services.list_active_releases(
            project_id=query.project_id,
            service_ids=(service.id,),
        )
        return GetServiceResult(
            service_id=service.id,
            project_id=service.project_id,
            source_repository_id=service.source_repository_id,
            configuration_revision=service.configuration_revision,
            specification=service.specification,
            active_releases=tuple(
                GetServiceReleaseResult(
                    environment_id=release.environment_id,
                    deployment_id=release.deployment_id,
                    activated_at=release.activated_at,
                )
                for release in active_releases
            ),
        )
