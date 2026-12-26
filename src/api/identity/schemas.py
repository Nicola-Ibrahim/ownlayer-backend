"""HTTP models shared by browser identity and session endpoints."""

from uuid import UUID

from pydantic import BaseModel, Field


# These distinct public response names are retained as separate OpenAPI components.
class BrowserPrincipalResponse(BaseModel):
    user_id: UUID
    session_id: UUID


class BrowserPrincipalIdentityResponse(BaseModel):
    user_id: UUID
    session_id: UUID


class BrowserIdentityResponse(BaseModel):
    principal: BrowserPrincipalIdentityResponse


class BrowserSessionResponse(BaseModel):
    csrf_token: str = Field(repr=False)
    principal: BrowserPrincipalResponse
