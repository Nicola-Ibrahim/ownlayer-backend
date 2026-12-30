"""Pure UTC lease creation and renewal policy."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hub.domain.errors import LeaseViolation

_UTC = UTC


def _require_utc(value: datetime, *, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise LeaseViolation(f"{field} must be a datetime.")
    if value.tzinfo is None or value.utcoffset() is None:
        raise LeaseViolation(f"{field} must be a timezone-aware UTC datetime.")
    if value.utcoffset() != timedelta(0):
        raise LeaseViolation(f"{field} must use UTC.")
    return value.astimezone(_UTC)


@dataclass(frozen=True, slots=True)
class ResourceLease:
    created_at: datetime
    expires_at: datetime
    max_lifetime_seconds: int

    def __post_init__(self) -> None:
        created_at = _require_utc(self.created_at, field="created_at")
        expires_at = _require_utc(self.expires_at, field="expires_at")
        object.__setattr__(self, "created_at", created_at)
        object.__setattr__(self, "expires_at", expires_at)
        if (
            isinstance(self.max_lifetime_seconds, bool)
            or not isinstance(self.max_lifetime_seconds, int)
            or self.max_lifetime_seconds <= 0
            or self.expires_at <= self.created_at
            or self.expires_at > self.created_at + timedelta(seconds=self.max_lifetime_seconds)
        ):
            raise LeaseViolation("Resource lease is invalid.")

    def is_expired(self, now: datetime) -> bool:
        current = _require_utc(now, field="now")
        return self.expires_at <= current

    @classmethod
    def start(
        cls, started_at: datetime, *, ttl_seconds: int, max_lifetime_seconds: int
    ) -> ResourceLease:
        started = _require_utc(started_at, field="started_at")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds <= 0:
            raise LeaseViolation("Lease duration must be a positive integer number of seconds.")
        if (
            isinstance(max_lifetime_seconds, bool)
            or not isinstance(max_lifetime_seconds, int)
            or max_lifetime_seconds <= 0
            or ttl_seconds > max_lifetime_seconds
        ):
            raise LeaseViolation("Requested lease exceeds the maximum lifetime.")
        return cls(
            started,
            started + timedelta(seconds=ttl_seconds),
            max_lifetime_seconds,
        )

    def renew(self, requested_expiry: datetime, *, now: datetime) -> ResourceLease:
        current_time = _require_utc(now, field="now")
        requested = _require_utc(requested_expiry, field="requested_expiry")
        maximum = self.created_at + timedelta(seconds=self.max_lifetime_seconds)
        if current_time < self.created_at or self.expires_at <= current_time:
            raise LeaseViolation("An expired lease cannot be renewed.")
        if requested <= self.expires_at:
            raise LeaseViolation("Renewal must extend the current lease expiry.")
        if requested > maximum:
            raise LeaseViolation("Requested expiry exceeds the maximum resource lifetime.")
        return ResourceLease(self.created_at, requested, self.max_lifetime_seconds)

    def cap_maximum_lifetime(self, maximum_lifetime_seconds: int) -> ResourceLease:
        if (
            isinstance(maximum_lifetime_seconds, bool)
            or not isinstance(maximum_lifetime_seconds, int)
            or maximum_lifetime_seconds <= 0
            or maximum_lifetime_seconds > self.max_lifetime_seconds
        ):
            raise LeaseViolation("Maximum resource lifetime cap is invalid.")
        if self.expires_at > self.created_at + timedelta(seconds=maximum_lifetime_seconds):
            raise LeaseViolation("Requested lease exceeds the maximum resource lifetime.")
        return ResourceLease(self.created_at, self.expires_at, maximum_lifetime_seconds)

    def rebase(self, accepted_at: datetime) -> ResourceLease:
        accepted = _require_utc(accepted_at, field="accepted_at")
        duration = self.expires_at - self.created_at
        return ResourceLease(
            created_at=accepted,
            expires_at=accepted + duration,
            max_lifetime_seconds=self.max_lifetime_seconds,
        )
