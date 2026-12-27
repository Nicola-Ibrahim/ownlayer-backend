"""Issue a replacement CSRF token for a validated browser session."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from identity.application.interfaces.security import TokenGenerator, TokenHasher
from identity.application.interfaces.sessions import SessionRepository
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, command_handler


class RecoverCsrfCommand(BaseModel, Command[str]):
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

    async def execute(self, _command: RecoverCsrfCommand) -> str:
        token = self._token_generator.generate()
        await self._sessions.update_csrf_digest(
            self._principal.session_id, self._token_hasher.digest(token)
        )
        return token
