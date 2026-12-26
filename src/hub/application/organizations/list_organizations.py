"""List organizations the authenticated user belongs to."""

from abc import ABC, abstractmethod
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Query, query_handler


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


class OrganizationListReader(ABC):
    @abstractmethod
    async def list_organizations(
        self, user_id: UUID, *, after: UUID | None, limit: int
    ) -> ListOrganizationsResult: ...


class ListOrganizationsQuery(BaseModel, Query[ListOrganizationsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.list", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListOrganizationsQuery)
class ListOrganizationsHandler:
    def __init__(self, reader: OrganizationListReader, principal: AuthenticatedPrincipal) -> None:
        self._reader = reader
        self._principal = principal

    async def execute(self, query: ListOrganizationsQuery) -> ListOrganizationsResult:
        return await self._reader.list_organizations(
            self._principal.user_id, after=query.after, limit=query.limit
        )
