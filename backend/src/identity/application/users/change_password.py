"""Change the current user's password and revoke existing credentials."""

import asyncio
from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.security import PasswordHasher
from identity.application.interfaces.sessions import SessionRepository
from identity.application.interfaces.users import UserRepository
from identity.domain.errors import SessionAuthenticationRejected
from identity.domain.user.password import NewPassword


class ChangePasswordResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    completed: bool = True


class ChangePasswordCommand(BaseModel, Command[ChangePasswordResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.password.change"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    current_password: str = Field(repr=False)
    new_password: str = Field(repr=False)


@command_handler(ChangePasswordCommand)
class ChangePasswordHandler:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        passwords: PasswordHasher,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._passwords = passwords
        self._principal = principal

    async def execute(self, command: ChangePasswordCommand) -> ChangePasswordResult:
        user_id = self._principal.user_id

        credentials = await self._users.get_credentials_by_user_id(user_id)
        if credentials is None or credentials.user.id != user_id:
            raise SessionAuthenticationRejected()
        password_matches = await asyncio.to_thread(
            self._passwords.verify,
            password=command.current_password,
            encoded=credentials.password_hash,
        )
        if not password_matches:
            raise SessionAuthenticationRejected()

        new_password = NewPassword(command.new_password)
        encoded_password = await asyncio.to_thread(
            self._passwords.hash, password=new_password.value
        )
        updated_user = credentials.user.credentials_changed()

        saved = await self._users.save_credentials(
            user=updated_user,
            expected_version=credentials.user.security_version,
            password_hash=encoded_password,
        )
        if not saved:
            raise SessionAuthenticationRejected()
        now = datetime.now(UTC)
        await self._sessions.revoke_all(user_id=user_id, now=now)
        await self._users.invalidate_password_setups(user_id=user_id, now=now)
        return ChangePasswordResult()
