"""HTTP request models for organization management."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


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


class TransferOrganizationOwnershipBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_owner_user_id: UUID
