"""Operator-issued beta admission and public invitation redemption."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from identity.application.interfaces.invitations import BetaInvitationRepository
from identity.application.interfaces.security import PasswordHasher, TokenGenerator, TokenHasher
from identity.application.interfaces.users import UserRepository
from identity.domain.errors import IdentityValidationError
from identity.domain.user.beta_invitation import BetaInvitation
from identity.domain.user.password import NewPassword
from identity.domain.user.user import User
from identity.domain.user.username import Username
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result


class IssueBetaInvitationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    invitation_id: UUID
    username: str
    secret: str = Field(repr=False)
    expires_at: datetime


class IssueBetaInvitationCommand(BaseModel, Command[IssueBetaInvitationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="identity.beta_invitations.issue", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    username: str


@command_handler(IssueBetaInvitationCommand)
class IssueBetaInvitationHandler:
    def __init__(
        self,
        invitations: BetaInvitationRepository,
        generator: TokenGenerator,
        hasher: TokenHasher,
    ) -> None:
        self._invitations = invitations
        self._generator = generator
        self._hasher = hasher

    async def execute(self, command: IssueBetaInvitationCommand) -> IssueBetaInvitationResult:
        username = Username(command.username)
        now = datetime.now(UTC)
        secret = self._generator.generate()
        invitation = BetaInvitation(
            id=uuid4(),
            username=username,
            token_digest=self._hasher.digest(secret),
            created_at=now,
            expires_at=now + timedelta(days=7),
        )
        await self._invitations.add(invitation)
        return IssueBetaInvitationResult(
            invitation_id=invitation.id,
            username=username.value,
            secret=secret,
            expires_at=invitation.expires_at,
        )


class AcceptBetaInvitationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    user_id: UUID
    username: str


class AcceptBetaInvitationCommand(BaseModel, Command[AcceptBetaInvitationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(mode="public")
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    secret: str = Field(repr=False, min_length=32)
    password: str = Field(repr=False)


@command_handler(AcceptBetaInvitationCommand, staged=True, persists_result=True)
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

    async def prepare(self, command: AcceptBetaInvitationCommand) -> DeferredExecution[str]:
        password = NewPassword(command.password)
        passwords = self._passwords

        async def hash_password() -> str:
            return await asyncio.to_thread(passwords.hash, password.value)

        return hash_password

    async def persist(
        self, command: AcceptBetaInvitationCommand, encoded_password: str
    ) -> Result[AcceptBetaInvitationResult]:
        invitation = await self._invitations.get_by_digest_for_update(
            self._hasher.digest(command.secret)
        )
        if invitation is None:
            raise IdentityValidationError("Beta invitation is invalid or expired")
        accepted = invitation.accept(now=datetime.now(UTC))
        user = User.register(
            uuid4(), invitation.username, accepted.accepted_at or datetime.now(UTC)
        )
        try:
            user_id = await self._users.add(user, encoded_password)
        except IdentityValidationError as error:
            raise IdentityValidationError("Beta invitation is invalid or expired") from error
        await self._invitations.save(accepted)
        return Result.ok(AcceptBetaInvitationResult(user_id=user_id, username=user.username.value))
