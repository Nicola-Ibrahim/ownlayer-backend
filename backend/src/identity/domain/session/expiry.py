"""Idle and absolute browser-session expiry values."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from identity.domain.errors import IdentityValidationError

_IDLE = timedelta(minutes=30)
_ABSOLUTE = timedelta(hours=8)


@dataclass(frozen=True, slots=True)
class SessionExpiry:
    idle_at: datetime
    absolute_at: datetime

    def __post_init__(self) -> None:
        if (
            self.idle_at.tzinfo is None
            or self.idle_at.utcoffset() is None
            or self.absolute_at.tzinfo is None
            or self.absolute_at.utcoffset() is None
        ):
            raise IdentityValidationError("Session expiry timestamps must be timezone-aware")
        if self.idle_at > self.absolute_at:
            raise IdentityValidationError("Idle session expiry cannot exceed absolute expiry")

    @classmethod
    def from_login(cls, now: datetime) -> SessionExpiry:
        return cls(now + _IDLE, now + _ABSOLUTE)

    def renew_idle(self, now: datetime) -> SessionExpiry:
        if now.tzinfo is None or now.utcoffset() is None:
            raise IdentityValidationError("Session touch time must be timezone-aware")
        if self.is_expired(now):
            raise IdentityValidationError("An expired session cannot be refreshed")
        return SessionExpiry(min(now + _IDLE, self.absolute_at), self.absolute_at)

    def is_expired(self, now: datetime) -> bool:
        if now.tzinfo is None or now.utcoffset() is None:
            raise IdentityValidationError("Session time must be timezone-aware")
        return now >= self.idle_at or now >= self.absolute_at
