"""List active members of an organization for its administrators and members."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.organizations import OrganizationRepository


class OrganizationMemberDetails(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    user_id: UUID
    role: str


class ListOrganizationMembersResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    items: tuple[OrganizationMemberDetails, ...]
    has_more: bool


class ListOrganizationMembersQuery(BaseModel, Query[ListOrganizationMembersResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.members.list", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    organization_id: UUID
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListOrganizationMembersQuery)
class ListOrganizationMembersHandler:
    def __init__(self, reader: OrganizationRepository) -> None:
        self._reader = reader

    async def execute(self, query: ListOrganizationMembersQuery) -> ListOrganizationMembersResult:
        members = await self._reader.list_member_page(
            query.organization_id, after=query.after, limit=query.limit + 1
        )
        return ListOrganizationMembersResult(
            items=tuple(
                OrganizationMemberDetails(user_id=member.user_id, role=member.role.value)
                for member in members[: query.limit]
            ),
            has_more=len(members) > query.limit,
        )
