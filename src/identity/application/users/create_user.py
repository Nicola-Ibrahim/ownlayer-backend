import asyncio
from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.interfaces.security import PasswordHasher
from identity.application.interfaces.users import UserRepository
from identity.domain.user.password import NewPassword
from identity.domain.user.user import User
from identity.domain.user.username import Username


class UserCreated(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    username: str


class CreateUserCommand(BaseModel, Command[UserCreated]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.users.create", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    username: str
    password: str = Field(repr=False)


@command_handler(CreateUserCommand)
class CreateUserHandler:
    def __init__(self, users: UserRepository, passwords: PasswordHasher) -> None:
        self._users = users
        self._passwords = passwords

    async def execute(self, command: CreateUserCommand) -> UserCreated:
        username = Username(command.username)
        password = NewPassword(command.password)
        now = datetime.now(UTC)
        user = User.register(user_id=uuid4(), username=username, now=now)
        encoded = await asyncio.to_thread(self._passwords.hash, password=password.value)

        user_id = await self._users.add(user=user, password_hash=encoded)
        return UserCreated(user_id=user_id, username=user.username.value)
