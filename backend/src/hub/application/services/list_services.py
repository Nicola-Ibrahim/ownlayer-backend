"""List services visible through project and repository authorization."""

from datetime import datetime
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.services import ServiceRepository
from hub.domain.delivery.specification import DeploymentSpecification
from hub.domain.services.active_release import ActiveServiceRelease
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class ListedServiceReleaseResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    environment_id: UUID
    deployment_id: UUID
    activated_at: datetime


class ListedServiceResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    service_id: UUID
    project_id: UUID
    source_repository_id: UUID
    configuration_revision: int
    specification: DeploymentSpecification
    active_releases: tuple[ListedServiceReleaseResult, ...] = ()


class ListServicesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    items: tuple[ListedServiceResult, ...]
    has_more: bool


class ListServicesQuery(BaseModel, Query[ListServicesResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="services.list", resource="service"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    project_id: UUID
    visibility: Literal["all", "assigned"] = "assigned"
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListServicesQuery)
class ListServicesHandler:
    def __init__(self, services: ServiceRepository, principal: AuthenticatedPrincipal) -> None:
        self._services = services
        self._principal = principal

    async def execute(self, query: ListServicesQuery) -> ListServicesResult:
        services = await self._services.list(
            project_id=query.project_id,
            user_id=self._principal.user_id,
            visibility=query.visibility,
            after=query.after,
            limit=query.limit + 1,
        )
        has_more = len(services) > query.limit
        services = services[: query.limit]
        releases = await self._services.list_active_releases(
            project_id=query.project_id,
            service_ids=tuple(service.id for service in services),
        )
        by_service: dict[UUID, list[ActiveServiceRelease]] = {}
        for release in releases:
            by_service.setdefault(release.service_id, []).append(release)
        return ListServicesResult(
            items=tuple(
                ListedServiceResult(
                    service_id=service.id,
                    project_id=service.project_id,
                    source_repository_id=service.source_repository_id,
                    configuration_revision=service.configuration_revision,
                    specification=service.specification,
                    active_releases=tuple(
                        ListedServiceReleaseResult(
                            environment_id=release.environment_id,
                            deployment_id=release.deployment_id,
                            activated_at=release.activated_at,
                        )
                        for release in by_service.get(service.id, ())
                    ),
                )
                for service in services
            ),
            has_more=has_more,
        )
