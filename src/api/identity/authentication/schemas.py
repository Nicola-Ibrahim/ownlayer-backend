"""HTTP request and response models for authentication."""

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from api.identity.schemas import BrowserSessionResponse


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=1024, repr=False)


class BetaInvitationAcceptanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: str = Field(min_length=32, max_length=256, repr=False)
    password: str = Field(min_length=1, max_length=1024, repr=False)


class LoginResponse(BrowserSessionResponse):
    absolute_expires_at: AwareDatetime


class LogoutAllResponse(BaseModel):
    revoked: int
