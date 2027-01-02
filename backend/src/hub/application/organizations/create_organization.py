"""Create a customer organization with its first owner atomically."""

from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.organizations import OrganizationRepository
from hub.domain.organizations.organization import (
    Organization,
    OrganizationMembership,
    OrganizationRole,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class CreateOrganizationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    name: str
    role: str


class CreateOrganizationCommand(BaseModel, Command[CreateOrganizationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.create", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: str = Field(min_length=1, max_length=120)


@command_handler(CreateOrganizationCommand)
class CreateOrganizationHandler:
    def __init__(
        self, organizations: OrganizationRepository, principal: AuthenticatedPrincipal
    ) -> None:
        self._organizations = organizations
        self._principal = principal

    async def execute(self, command: CreateOrganizationCommand) -> CreateOrganizationResult:
        now = datetime.now(UTC)
        organization = Organization(uuid4(), command.name.strip(), now)
        owner = OrganizationMembership(
            organization.id, self._principal.user_id, OrganizationRole.OWNER, now
        )
        await self._organizations.create(organization, owner)
        return CreateOrganizationResult(
            organization_id=organization.id, name=organization.name, role=owner.role.value
        )
