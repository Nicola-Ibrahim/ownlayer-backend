"""List organizations the authenticated user belongs to."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.organizations import OrganizationRepository
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class OrganizationSummary(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    organization_id: UUID
    name: str
    role: str
    max_projects: int | None
    max_members: int | None


class ListOrganizationsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    items: tuple[OrganizationSummary, ...]
    has_more: bool


class ListOrganizationsQuery(BaseModel, Query[ListOrganizationsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.list", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListOrganizationsQuery)
class ListOrganizationsHandler:
    def __init__(self, reader: OrganizationRepository, principal: AuthenticatedPrincipal) -> None:
        self._reader = reader
        self._principal = principal

    async def execute(self, query: ListOrganizationsQuery) -> ListOrganizationsResult:
        return await self._reader.list_organizations(
            self._principal.user_id, after=query.after, limit=query.limit
        )
