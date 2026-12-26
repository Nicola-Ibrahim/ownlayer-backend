"""Project HTTP response models."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from api.core.schemas import Contract


class EnvironmentView(Contract):
    id: UUID
    name: str
    lifetime: Literal["ephemeral", "persistent"] = "ephemeral"
    maximum_lifetime_seconds: int | None
    customer_server_id: UUID | None = None
    domain: str | None = None


class ProjectView(Contract):
    project_id: UUID
    organization_id: UUID
    name: str
    environments: list[EnvironmentView]


class ProjectPage(Contract):
    items: list[ProjectView]
    next_cursor: str | None


class ProjectUpdateBody(Contract):
    name: str = Field(min_length=1, max_length=100)


class ProjectEnvironmentCreateBody(Contract):
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    lifetime: Literal["ephemeral", "persistent"] = "ephemeral"
    maximum_lifetime_seconds: int | None = Field(default=None, strict=True, ge=1, le=2_592_000)

    @model_validator(mode="after")
    def validate_lifetime_policy(self) -> "ProjectEnvironmentCreateBody":
        if self.lifetime == "persistent":
            if self.maximum_lifetime_seconds is not None:
                raise ValueError("Persistent environments cannot expire automatically")
        elif self.maximum_lifetime_seconds is None:
            object.__setattr__(self, "maximum_lifetime_seconds", 86_400)
        return self


class EnvironmentPolicyBody(Contract):
    lifetime: Literal["ephemeral", "persistent"] = "ephemeral"
    maximum_lifetime_seconds: int | None = Field(default=None, strict=True, ge=1, le=2_592_000)

    @model_validator(mode="after")
    def validate_lifetime_policy(self) -> "EnvironmentPolicyBody":
        if self.lifetime == "persistent":
            if self.maximum_lifetime_seconds is not None:
                raise ValueError("Persistent environments cannot expire automatically")
        elif self.maximum_lifetime_seconds is None:
            object.__setattr__(self, "maximum_lifetime_seconds", 86_400)
        return self


class EnvironmentPolicyView(Contract):
    project_id: UUID
    environment_id: UUID
    lifetime: Literal["ephemeral", "persistent"]
    maximum_lifetime_seconds: int | None


class MembershipBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["developer", "admin"]


class ProjectMemberView(Contract):
    user_id: UUID
    username: str
    role: str
    is_active: bool


class ProjectMemberPage(Contract):
    items: list[ProjectMemberView]
    next_cursor: str | None
