"""Read the authenticated browser session established by the Identity Facade."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class CurrentSessionResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    session_id: UUID


class GetCurrentSessionQuery(BaseModel, Query[CurrentSessionResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.session.current", resource="session"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


@query_handler(GetCurrentSessionQuery)
class GetCurrentSessionHandler:
    def __init__(self, principal: AuthenticatedPrincipal) -> None:
        self._principal = principal

    async def execute(self, _query: GetCurrentSessionQuery) -> CurrentSessionResult:
        return CurrentSessionResult(
            user_id=self._principal.user_id,
            session_id=self._principal.session_id,
        )
