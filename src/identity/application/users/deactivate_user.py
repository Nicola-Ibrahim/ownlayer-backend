from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.contracts import HubAccountDeactivation
from identity.application.interfaces.sessions import SessionRepository
from identity.application.interfaces.users import UserRepository
from identity.domain.errors import IdentityValidationError


class DeactivateUserResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    completed: bool = True


class DeactivateUserCommand(BaseModel, Command[DeactivateUserResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.users.deactivate", mode="internal"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    user_id: UUID


@command_handler(DeactivateUserCommand)
class DeactivateUserHandler:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        hub_account_deactivation: HubAccountDeactivation,
    ) -> None:
        self.users = users
        self.sessions = sessions
        self.hub_account_deactivation = hub_account_deactivation

    async def execute(self, command: DeactivateUserCommand) -> DeactivateUserResult:
        user = await self.users.get_for_update(command.user_id)
        if user is None:
            raise IdentityValidationError("User does not exist")
        if not await self.hub_account_deactivation.allow_user_deactivation(command.user_id):
            raise IdentityValidationError(
                "A project must retain an active administrator; retry if membership changed"
            )
        deactivated = user.deactivate()
        if deactivated == user:
            return DeactivateUserResult()

        now = datetime.now(UTC)
        await self.users.save(deactivated)
        await self.hub_account_deactivation.demote_user_admin_memberships(user.id)
        await self.sessions.revoke_all(user_id=user.id, now=now)
        await self.users.invalidate_password_setups(user_id=user.id, now=now)
        return DeactivateUserResult()
