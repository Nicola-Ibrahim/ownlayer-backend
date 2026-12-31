"""Accept an expiring beta invitation and create its user atomically."""

import asyncio
from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.interfaces.invitations import BetaInvitationRepository
from identity.application.interfaces.security import PasswordHasher, TokenHasher
from identity.application.interfaces.users import UserRepository
from identity.domain.errors import IdentityValidationError
from identity.domain.user.password import NewPassword
from identity.domain.user.user import User


class AcceptBetaInvitationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    username: str


class AcceptBetaInvitationCommand(BaseModel, Command[AcceptBetaInvitationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(mode="public")
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    secret: str = Field(repr=False, min_length=32)
    password: str = Field(repr=False)


@command_handler(AcceptBetaInvitationCommand)
class AcceptBetaInvitationHandler:
    def __init__(
        self,
        invitations: BetaInvitationRepository,
        users: UserRepository,
        passwords: PasswordHasher,
        hasher: TokenHasher,
    ) -> None:
        self._invitations = invitations
        self._users = users
        self._passwords = passwords
        self._hasher = hasher

    async def execute(self, command: AcceptBetaInvitationCommand) -> AcceptBetaInvitationResult:
        password = NewPassword(command.password)
        encoded_password = await asyncio.to_thread(self._passwords.hash, password=password.value)
        digest = self._hasher.digest(command.secret)
        invitation = await self._invitations.get_by_digest_for_update(digest)
        if invitation is None:
            raise IdentityValidationError("Beta invitation is invalid or expired")
        try:
            now = datetime.now(UTC)
            accepted = invitation.accept(now=now)
            user = User.register(
                user_id=uuid4(),
                username=invitation.username,
                now=now,
            )
            user_id = await self._users.add(user=user, password_hash=encoded_password)
        except IdentityValidationError as error:
            raise IdentityValidationError("Beta invitation is invalid or expired") from error
        await self._invitations.save(accepted)
        return AcceptBetaInvitationResult(user_id=user_id, username=user.username.value)
