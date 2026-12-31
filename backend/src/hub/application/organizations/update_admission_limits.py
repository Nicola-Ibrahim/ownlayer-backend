"""Set optional per-organization project and member admission caps."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.shared.errors import HubApplicationError


class OrganizationAdmissionLimitsUpdated(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    max_projects: int | None
    max_members: int | None


class UpdateOrganizationAdmissionLimitsCommand(
    BaseModel, Command[OrganizationAdmissionLimitsUpdated]
):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.admission_limits.update", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    max_projects: int | None = Field(ge=1, le=100_000)
    max_members: int | None = Field(ge=1, le=100_000)


@command_handler(UpdateOrganizationAdmissionLimitsCommand)
class UpdateOrganizationAdmissionLimitsHandler:
    def __init__(self, organizations: OrganizationRepository) -> None:
        self._organizations = organizations

    async def execute(
        self, command: UpdateOrganizationAdmissionLimitsCommand
    ) -> OrganizationAdmissionLimitsUpdated:
        organization = await self._organizations.get_for_update(command.organization_id)
        if organization is None or not organization.active:
            raise HubApplicationError(
                "organization_not_found", "Organization not found", kind="not_found"
            )
        updated = organization.set_admission_limits(
            max_projects=command.max_projects,
            max_members=command.max_members,
        )
        if not await self._organizations.save_admission_limits(updated):
            raise HubApplicationError(
                "organization_not_found", "Organization not found", kind="not_found"
            )
        return OrganizationAdmissionLimitsUpdated(
            organization_id=updated.id,
            max_projects=updated.max_projects,
            max_members=updated.max_members,
        )
