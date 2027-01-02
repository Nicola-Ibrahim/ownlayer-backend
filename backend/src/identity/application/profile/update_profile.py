from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.users import UserRepository
from identity.domain.errors import SessionAuthenticationRejected


class UpdateProfileResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    username: str
    display_name: str | None


class UpdateProfileCommand(BaseModel, Command[UpdateProfileResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.profile.update"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    display_name: str | None


@command_handler(UpdateProfileCommand)
class UpdateProfileHandler:
    def __init__(self, users: UserRepository, principal: AuthenticatedPrincipal) -> None:
        self.users = users
        self.principal = principal

    async def execute(self, command: UpdateProfileCommand) -> UpdateProfileResult:
        user = await self.users.get_for_update(self.principal.user_id)
        if user is None:
            raise SessionAuthenticationRejected()
        updated_user = user.change_display_name(command.display_name)
        await self.users.save(updated_user)
        return UpdateProfileResult(
            user_id=updated_user.id,
            username=updated_user.username.value,
            display_name=(
                updated_user.display_name.value if updated_user.display_name is not None else None
            ),
        )
