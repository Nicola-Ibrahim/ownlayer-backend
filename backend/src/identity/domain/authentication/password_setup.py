"""One-time password setup credential lifecycle."""

from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from identity.domain.errors import IdentityValidationError
from identity.domain.user.user import User


@dataclass(frozen=True, slots=True)
class PasswordSetup:
    id: UUID
    user_id: UUID
    issued_at: datetime
    expires_at: datetime
    consumed_at: datetime | None
    invalidated_at: datetime | None = None

    def __post_init__(self) -> None:
        timestamps = (self.issued_at, self.expires_at)
        if any(value.tzinfo is None or value.utcoffset() is None for value in timestamps):
            raise IdentityValidationError("Password setup timestamps must be timezone-aware")
        lifecycle_times = (self.consumed_at, self.invalidated_at)
        if (
            self.expires_at <= self.issued_at
            or any(
                value is not None
                and (value.tzinfo is None or value.utcoffset() is None or value < self.issued_at)
                for value in lifecycle_times
            )
            or (self.consumed_at is not None and self.consumed_at >= self.expires_at)
            or (self.consumed_at is not None and self.invalidated_at is not None)
        ):
            raise IdentityValidationError("Password setup lifecycle is invalid")

    @classmethod
    def issue(
        cls, setup_id: UUID, user: User, *, issued_at: datetime, expires_at: datetime
    ) -> PasswordSetup:
        if not user.is_active:
            raise IdentityValidationError("An inactive user cannot receive password setup")
        return cls(setup_id, user.id, issued_at, expires_at, None)

    def consume(self, *, now: datetime, user: User) -> PasswordSetup | None:
        if (
            user.id != self.user_id
            or not user.is_active
            or self.consumed_at is not None
            or self.invalidated_at is not None
            or now.tzinfo is None
            or now.utcoffset() is None
            or now < self.issued_at
            or self.expires_at <= now
        ):
            return None
        return replace(self, consumed_at=now)

    def invalidate(self, *, now: datetime) -> PasswordSetup:
        if now.tzinfo is None or now.utcoffset() is None:
            raise IdentityValidationError("Password setup invalidation time must be timezone-aware")
        if self.consumed_at is not None or self.invalidated_at is not None:
            return self
        return replace(self, invalidated_at=now)
