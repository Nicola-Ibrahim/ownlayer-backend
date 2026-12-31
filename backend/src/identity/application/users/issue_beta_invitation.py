"""Issue an operator-managed beta invitation."""

from datetime import UTC, datetime, timedelta
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.interfaces.invitations import BetaInvitationRepository
from identity.application.interfaces.security import TokenGenerator, TokenHasher
from identity.domain.user.beta_invitation import BetaInvitation
from identity.domain.user.username import Username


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
