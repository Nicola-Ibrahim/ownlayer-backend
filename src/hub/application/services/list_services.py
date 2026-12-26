"""List services visible through project and repository authorization."""

from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.services import ServiceRepository
from hub.application.services.create_service import ServiceResult, _result
from hub.domain.services.active_release import ActiveServiceRelease
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Query, query_handler


class ListServicesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    items: tuple[ServiceResult, ...]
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
                _result(service, tuple(by_service.get(service.id, ()))) for service in services
            ),
            has_more=has_more,
        )
