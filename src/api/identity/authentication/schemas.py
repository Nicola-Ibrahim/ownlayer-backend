"""HTTP request and response models for authentication."""

from pydantic import AwareDatetime, Field

from api.core.schemas import Contract
from api.identity.schemas import BrowserSessionResponse


class LoginRequest(Contract):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=1024, repr=False)


class BetaInvitationAcceptanceRequest(Contract):
    secret: str = Field(min_length=32, max_length=256, repr=False)
    password: str = Field(min_length=1, max_length=1024, repr=False)


class LoginResponse(BrowserSessionResponse):
    absolute_expires_at: AwareDatetime


class LogoutAllResponse(Contract):
    revoked: int
