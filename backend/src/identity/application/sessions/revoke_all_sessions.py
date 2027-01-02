from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.sessions import SessionRepository


class RevokeAllSessionsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    revoked: int


class RevokeAllSessionsCommand(BaseModel, Command[RevokeAllSessionsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.sessions.revoke_all"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


@command_handler(RevokeAllSessionsCommand)
class RevokeAllSessionsHandler:
    def __init__(self, sessions: SessionRepository, principal: AuthenticatedPrincipal) -> None:
        self.sessions = sessions
        self.principal = principal

    async def execute(self, command: RevokeAllSessionsCommand) -> RevokeAllSessionsResult:
        now = datetime.now(UTC)
        revoked = await self.sessions.revoke_all(user_id=self.principal.user_id, now=now)
        return RevokeAllSessionsResult(revoked=revoked)
