from datetime import UTC, datetime, timedelta
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.interfaces.security import TokenGenerator, TokenHasher
from identity.application.interfaces.users import UserRepository
from identity.domain.authentication.password_setup import PasswordSetup
from identity.domain.errors import IdentityValidationError


class PasswordSetupStarted(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    user_id: UUID
    secret: str = Field(repr=False)


class StartPasswordSetupCommand(BaseModel, Command[PasswordSetupStarted]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.password_setup.start", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    user_id: UUID


@command_handler(StartPasswordSetupCommand)
class StartPasswordSetupHandler:
    def __init__(
        self,
        users: UserRepository,
        generator: TokenGenerator,
        hasher: TokenHasher,
    ) -> None:
        self.users = users
        self.generator = generator
        self.hasher = hasher

    async def execute(self, command: StartPasswordSetupCommand) -> PasswordSetupStarted:
        secret, now = self.generator.generate(), datetime.now(UTC)
        user = await self.users.get_for_update(command.user_id)
        if user is None:
            raise IdentityValidationError("User does not exist or is disabled")
        setup = PasswordSetup.issue(
            setup_id=uuid4(),
            user=user,
            issued_at=now,
            expires_at=now + timedelta(hours=1),
        )
        await self.users.add_password_setup(
            setup=setup,
            digest=self.hasher.digest(secret),
        )
        return PasswordSetupStarted(user_id=user.id, secret=secret)
