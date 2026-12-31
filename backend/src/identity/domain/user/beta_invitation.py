"""One-time invitation granting an account access to the private beta."""

from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from identity.domain.errors import IdentityValidationError
from identity.domain.user.username import Username


@dataclass(frozen=True, slots=True)
class BetaInvitation:
    id: UUID
    username: Username
    token_digest: str
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID) or not isinstance(self.username, Username):
            raise IdentityValidationError("Beta invitation identity is invalid")
        if not isinstance(self.token_digest, str) or len(self.token_digest) != 64:
            raise IdentityValidationError("Beta invitation credential is invalid")
        if self.created_at.tzinfo is None or self.expires_at.tzinfo is None:
            raise IdentityValidationError("Beta invitation timestamps must be timezone-aware")
        if self.expires_at <= self.created_at:
            raise IdentityValidationError("Beta invitation expiry is invalid")

    def accept(self, *, now: datetime) -> BetaInvitation:
        if self.accepted_at is not None or now >= self.expires_at:
            raise IdentityValidationError("Beta invitation is invalid or expired")
        return replace(self, accepted_at=now)
