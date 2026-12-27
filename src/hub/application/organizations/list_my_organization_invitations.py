"""List invitations belonging to the authenticated user."""

from abc import ABC, abstractmethod
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.organizations.invite_organization_member import OrganizationInvitationResult
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Query, query_handler


class MyOrganizationInvitationsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    items: tuple[OrganizationInvitationResult, ...]
    has_more: bool


class ListMyOrganizationInvitationsQuery(BaseModel, Query[MyOrganizationInvitationsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.invitations.list", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


class OrganizationInvitationReader(ABC):
    @abstractmethod
    async def list_my_invitations(
        self, user_id: UUID, *, after: UUID | None, limit: int
    ) -> MyOrganizationInvitationsResult: ...


@query_handler(ListMyOrganizationInvitationsQuery)
class ListMyOrganizationInvitationsHandler:
    def __init__(
        self, reader: OrganizationInvitationReader, principal: AuthenticatedPrincipal
    ) -> None:
        self._reader = reader
        self._principal = principal

    async def execute(
        self, query: ListMyOrganizationInvitationsQuery
    ) -> MyOrganizationInvitationsResult:
        return await self._reader.list_my_invitations(
            self._principal.user_id, after=query.after, limit=query.limit
        )
