from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.sessions import SessionRepository
from identity.application.sessions.revoke_session import revoke_session


class LogoutResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    completed: bool = True


class LogoutCommand(BaseModel, Command[LogoutResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.sessions.logout"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


@command_handler(LogoutCommand)
class LogoutHandler:
    def __init__(
        self,
        sessions: SessionRepository,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self.sessions = sessions
        self.principal = principal

    async def execute(self, command: LogoutCommand) -> LogoutResult:
        now = datetime.now(UTC)
        await revoke_session(
            sessions=self.sessions,
            user_id=self.principal.user_id,
            session_id=self.principal.session_id,
            at=now,
        )
        return LogoutResult()
