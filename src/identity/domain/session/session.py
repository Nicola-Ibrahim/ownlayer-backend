"""Authenticated browser session lifecycle."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

from identity.domain.errors import IdentityValidationError, SessionAuthenticationRejected
from identity.domain.session.expiry import SessionExpiry
from identity.domain.user.user import User

_ACTIVITY_TOUCH_INTERVAL = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class Session:
    id: UUID
    user_id: UUID
    security_version: int
    created_at: datetime
    last_seen_at: datetime
    expiry: SessionExpiry
    revoked_at: datetime | None

    def __post_init__(self) -> None:
        timestamps = (self.created_at, self.last_seen_at)
        if any(value.tzinfo is None or value.utcoffset() is None for value in timestamps):
            raise IdentityValidationError("Session timestamps must be timezone-aware")
        if self.revoked_at is not None and (
            self.revoked_at.tzinfo is None or self.revoked_at.utcoffset() is None
        ):
            raise IdentityValidationError("Session revocation time must be timezone-aware")
        if (
            self.last_seen_at < self.created_at
            or self.last_seen_at >= self.expiry.idle_at
            or self.last_seen_at >= self.expiry.absolute_at
            or (self.revoked_at is not None and self.revoked_at < self.created_at)
            or self.expiry.idle_at <= self.created_at
            or self.expiry.absolute_at <= self.created_at
            or isinstance(self.security_version, bool)
            or not isinstance(self.security_version, int)
            or self.security_version < 1
        ):
            raise IdentityValidationError("Session state is invalid")

    @classmethod
    def start(cls, session_id: UUID, user: User, now: datetime) -> Session:
        if now.tzinfo is None or now.utcoffset() is None:
            raise IdentityValidationError("Session start time must be timezone-aware")
        if not user.is_active:
            raise IdentityValidationError("An inactive user cannot start a session")
        return cls(
            session_id,
            user.id,
            user.security_version,
            now,
            now,
            SessionExpiry.from_login(now),
            None,
        )

    def is_valid(self, *, user: User, now: datetime) -> bool:
        if now.tzinfo is None or now.utcoffset() is None:
            raise IdentityValidationError("Session validation time must be timezone-aware")
        return (
            user.id == self.user_id
            and user.is_active
            and user.security_version == self.security_version
            and self.revoked_at is None
            and now < self.expiry.idle_at
            and now < self.expiry.absolute_at
        )

    def require_valid(self, *, user: User, now: datetime) -> None:
        if not self.is_valid(user=user, now=now):
            raise SessionAuthenticationRejected()

    def refresh(self, *, user: User, at: datetime) -> Session:
        if at.tzinfo is None or at.utcoffset() is None:
            raise IdentityValidationError("Session refresh time must be timezone-aware")
        self.require_valid(user=user, now=at)
        if at < self.last_seen_at:
            raise IdentityValidationError("Session activity cannot precede its last activity")
        if at - self.last_seen_at < _ACTIVITY_TOUCH_INTERVAL:
            return self
        return replace(self, last_seen_at=at, expiry=self.expiry.renew_idle(at))

    def revoke(self, at: datetime) -> Session:
        if at.tzinfo is None or at.utcoffset() is None:
            raise IdentityValidationError("Session revocation time must be timezone-aware")
        if self.revoked_at is not None:
            return self
        return replace(self, revoked_at=at)
