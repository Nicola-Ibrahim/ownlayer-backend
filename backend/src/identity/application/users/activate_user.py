from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.interfaces.users import UserRepository
from identity.domain.errors import IdentityValidationError


class ActivateUserResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    completed: bool = True


class ActivateUserCommand(BaseModel, Command[ActivateUserResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.users.activate", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    user_id: UUID


@command_handler(ActivateUserCommand)
class ActivateUserHandler:
    def __init__(self, users: UserRepository) -> None:
        self.users = users

    async def execute(self, command: ActivateUserCommand) -> ActivateUserResult:
        user = await self.users.get_for_update(command.user_id)
        if user is None:
            raise IdentityValidationError("User does not exist")
        activated = user.activate()
        if activated == user:
            return ActivateUserResult()
        await self.users.save(activated)
        await self.users.invalidate_password_setups(user_id=user.id, now=datetime.now(UTC))
        return ActivateUserResult()
