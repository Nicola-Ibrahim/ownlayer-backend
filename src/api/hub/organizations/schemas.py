"""HTTP request models for organization management."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.organizations.invite_organization_member import OrganizationInvitationResult
from hub.application.organizations.list_organization_members import OrganizationMemberDetails
from hub.application.organizations.list_organizations import OrganizationSummary


class CreateOrganizationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)


class OrganizationProjectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)


class InviteOrganizationMemberBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: UUID
    role: str = Field(default="member", pattern="^(admin|member)$")


class OrganizationAdmissionLimitsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_projects: int | None = Field(ge=1, le=100_000)
    max_members: int | None = Field(ge=1, le=100_000)


class OrganizationPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OrganizationSummary]
    next_cursor: str | None


class OrganizationMemberPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OrganizationMemberDetails]
    next_cursor: str | None


class OrganizationInvitationPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OrganizationInvitationResult]
    next_cursor: str | None


class TransferOrganizationOwnershipBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_owner_user_id: UUID
