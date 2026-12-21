"""Shared claim ownership and expiry comparisons for durable executions."""

from datetime import datetime
from uuid import UUID


def claim_is_current(
    *, claim_token: UUID | None, claim_expires_at: datetime | None, token: UUID, now: datetime
) -> bool:
    return claim_token == token and claim_expires_at is not None and claim_expires_at > now


def claim_is_expired(*, claim_expires_at: datetime | None, now: datetime) -> bool:
    return claim_expires_at is not None and claim_expires_at <= now
