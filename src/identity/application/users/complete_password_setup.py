import asyncio
from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field

from identity.application.interfaces.security import PasswordHasher, TokenHasher
from identity.application.interfaces.sessions import SessionRepository
from identity.application.interfaces.users import UserRepository
from identity.domain.authentication.password_setup import PasswordSetup
from identity.domain.errors import IdentityValidationError
from identity.domain.user.password import NewPassword
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result


class CompletePasswordSetupResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    completed: bool = True


class CompletePasswordSetupCommand(BaseModel, Command[CompletePasswordSetupResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(mode="public")

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    secret: str = Field(repr=False)
    new_password: str = Field(repr=False)


@command_handler(CompletePasswordSetupCommand, staged=True, persists_result=True)
class CompletePasswordSetupHandler:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        passwords: PasswordHasher,
        hasher: TokenHasher,
    ) -> None:
        self.users = users
        self.sessions = sessions
        self.passwords = passwords
        self.hasher = hasher

    async def prepare(self, command: CompletePasswordSetupCommand) -> DeferredExecution[str]:
        password = NewPassword(command.new_password)
        passwords = self.passwords

        async def hash_password() -> str:
            return await asyncio.to_thread(passwords.hash, password.value)

        return hash_password

    async def persist(
        self, command: CompletePasswordSetupCommand, encoded: str
    ) -> Result[CompletePasswordSetupResult]:
        now = datetime.now(UTC)
        digest = self.hasher.digest(command.secret)
        loaded = await self.users.load_password_setup_for_update(digest)
        if loaded is None:
            raise IdentityValidationError("Password setup credential is invalid or expired")
        user, setup = loaded
        consumed_setup: PasswordSetup | None = setup.consume(now=now, user=user)
        if consumed_setup is None:
            raise IdentityValidationError("Password setup credential is invalid or expired")
        updated_user = user.credentials_changed()
        await self.users.consume_password_setup(
            setup=consumed_setup,
            user=updated_user,
            password_hash=encoded,
        )
        await self.sessions.revoke_all(user.id, now)
        return Result.ok(CompletePasswordSetupResult())
