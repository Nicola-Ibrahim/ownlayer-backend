"""Complete an expiring password setup and update credentials atomically."""

import asyncio
from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.interfaces.security import PasswordHasher, TokenHasher
from identity.application.interfaces.sessions import SessionRepository
from identity.application.interfaces.users import UserRepository
from identity.domain.authentication.password_setup import PasswordSetup
from identity.domain.errors import IdentityValidationError
from identity.domain.user.password import NewPassword


class CompletePasswordSetupResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    completed: bool = True


class CompletePasswordSetupCommand(BaseModel, Command[CompletePasswordSetupResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(mode="public")

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    secret: str = Field(repr=False)
    new_password: str = Field(repr=False)


@command_handler(CompletePasswordSetupCommand)
class CompletePasswordSetupHandler:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        passwords: PasswordHasher,
        hasher: TokenHasher,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._passwords = passwords
        self._hasher = hasher

    async def execute(self, command: CompletePasswordSetupCommand) -> CompletePasswordSetupResult:
        password = NewPassword(command.new_password)
        encoded_password = await asyncio.to_thread(self._passwords.hash, password=password.value)
        digest = self._hasher.digest(command.secret)
        loaded = await self._users.load_password_setup_for_update(digest)
        if loaded is None:
            raise IdentityValidationError("Password setup credential is invalid or expired")
        user, setup = loaded
        now = datetime.now(UTC)
        consumed_setup: PasswordSetup | None = setup.consume(now=now, user=user)
        if consumed_setup is None:
            raise IdentityValidationError("Password setup credential is invalid or expired")
        updated_user = user.credentials_changed()
        await self._users.consume_password_setup(
            setup=consumed_setup,
            user=updated_user,
            password_hash=encoded_password,
        )
        await self._sessions.revoke_all(user_id=user.id, now=now)
        return CompletePasswordSetupResult()
