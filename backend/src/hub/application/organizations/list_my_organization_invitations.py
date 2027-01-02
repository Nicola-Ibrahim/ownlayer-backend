"""List invitations belonging to the authenticated user."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.organizations.invite_organization_member import OrganizationInvitationResult
from identity.application.authentication.session_validation import AuthenticatedPrincipal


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


@query_handler(ListMyOrganizationInvitationsQuery)
class ListMyOrganizationInvitationsHandler:
    def __init__(self, reader: OrganizationRepository, principal: AuthenticatedPrincipal) -> None:
        self._reader = reader
        self._principal = principal

    async def execute(
        self, query: ListMyOrganizationInvitationsQuery
    ) -> MyOrganizationInvitationsResult:
        return await self._reader.list_my_invitations(
            self._principal.user_id, after=query.after, limit=query.limit
        )
