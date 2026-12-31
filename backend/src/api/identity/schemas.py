"""HTTP models shared by browser identity and session endpoints."""

from uuid import UUID

from pydantic import Field

from api.core.schemas import Contract


# These distinct public response names are retained as separate OpenAPI components.
class BrowserPrincipalResponse(Contract):
    user_id: UUID
    session_id: UUID


class BrowserPrincipalIdentityResponse(Contract):
    user_id: UUID
    session_id: UUID


class BrowserIdentityResponse(Contract):
    principal: BrowserPrincipalIdentityResponse


class BrowserSessionResponse(Contract):
    csrf_token: str = Field(repr=False)
    principal: BrowserPrincipalResponse
