"""Per-username login throttling state and its transition policy."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from identity.domain.errors import IdentityValidationError


@dataclass(frozen=True, slots=True)
class LoginThrottlePolicy:
    failure_limit: int = 6
    failure_window: timedelta = timedelta(minutes=15)
    lock_duration: timedelta = timedelta(minutes=15)

    def __post_init__(self) -> None:
        if (
            isinstance(self.failure_limit, bool)
            or self.failure_limit < 1
            or self.failure_window <= timedelta(0)
            or self.lock_duration <= timedelta(0)
        ):
            raise IdentityValidationError("Login throttling policy is invalid")


@dataclass(frozen=True, slots=True)
class LoginThrottle:
    username_digest: str
    failed_attempts: int
    window_started_at: datetime
    locked_until: datetime | None = None

    def __post_init__(self) -> None:
        if not self.username_digest or self.failed_attempts < 0:
            raise IdentityValidationError("Login throttling state is invalid")
        if self.window_started_at.tzinfo is None or (
            self.locked_until is not None and self.locked_until.tzinfo is None
        ):
            raise IdentityValidationError("Login throttling timestamps must be timezone-aware")

    def is_locked(self, now: datetime) -> bool:
        self._require_aware(now)
        return self.locked_until is not None and self.locked_until > now

    def record_failure(self, now: datetime, policy: LoginThrottlePolicy) -> LoginThrottle:
        self._require_aware(now)
        if self.is_locked(now):
            return self
        state = self
        if self.window_started_at + policy.failure_window <= now:
            state = replace(self, failed_attempts=0, window_started_at=now, locked_until=None)
        failed_attempts = state.failed_attempts + 1
        locked_until = (
            now + policy.lock_duration if failed_attempts >= policy.failure_limit else None
        )
        return replace(state, failed_attempts=failed_attempts, locked_until=locked_until)

    def reset(self, now: datetime) -> LoginThrottle:
        self._require_aware(now)
        return replace(self, failed_attempts=0, window_started_at=now, locked_until=None)

    @staticmethod
    def _require_aware(value: datetime) -> None:
        if value.tzinfo is None or value.utcoffset() is None:
            raise IdentityValidationError("Login throttling time must be timezone-aware")
