"""Issue a replacement CSRF token for a validated browser session."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.interfaces.security import TokenGenerator, TokenHasher
from identity.application.interfaces.sessions import SessionRepository
from identity.contracts import AuthenticatedPrincipal


class RecoverCsrfResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    token: str = Field(repr=False)


class RecoverCsrfCommand(BaseModel, Command[RecoverCsrfResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.csrf.recover", resource="session"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


@command_handler(RecoverCsrfCommand)
class RecoverCsrfHandler:
    def __init__(
        self,
        sessions: SessionRepository,
        token_generator: TokenGenerator,
        token_hasher: TokenHasher,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._sessions = sessions
        self._token_generator = token_generator
        self._token_hasher = token_hasher
        self._principal = principal

    async def execute(self, _command: RecoverCsrfCommand) -> RecoverCsrfResult:
        token = self._token_generator.generate()
        await self._sessions.update_csrf_digest(
            session_id=self._principal.session_id,
            csrf_digest=self._token_hasher.digest(token),
        )
        return RecoverCsrfResult(token=token)
