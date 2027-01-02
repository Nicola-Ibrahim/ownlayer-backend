"""Shared idempotent revocation behavior for owned browser sessions."""

from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.sessions import SessionRepository


class RevokeSessionResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    completed: bool = True


class RevokeSessionCommand(BaseModel, Command[RevokeSessionResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.sessions.revoke", resource="session"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    session_id: UUID


async def revoke_session(
    sessions: SessionRepository, *, user_id: UUID, session_id: UUID, at: datetime
) -> None:
    session = await sessions.get_for_update(user_id=user_id, session_id=session_id)
    if session is None:
        return
    revoked = session.revoke(at=at)
    if revoked is not session:
        await sessions.save(revoked)


@command_handler(RevokeSessionCommand)
class RevokeSessionHandler:
    def __init__(self, sessions: SessionRepository, principal: AuthenticatedPrincipal) -> None:
        self.sessions = sessions
        self.principal = principal

    async def execute(self, command: RevokeSessionCommand) -> RevokeSessionResult:
        now = datetime.now(UTC)
        await revoke_session(
            sessions=self.sessions,
            user_id=self.principal.user_id,
            session_id=command.session_id,
            at=now,
        )
        return RevokeSessionResult()
