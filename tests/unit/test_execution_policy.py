from datetime import UTC, datetime, timedelta
from uuid import uuid4

from hub.domain.execution.claim import claim_is_current, claim_is_expired
from hub.domain.execution.policy import linear_retry_delay


def test_current_claim_requires_matching_token_and_future_expiry() -> None:
    token = uuid4()
    now = datetime.now(UTC)

    assert claim_is_current(
        claim_token=token,
        claim_expires_at=now + timedelta(seconds=1),
        token=token,
        now=now,
    )
    assert not claim_is_current(
        claim_token=uuid4(),
        claim_expires_at=now + timedelta(seconds=1),
        token=token,
        now=now,
    )
    assert not claim_is_current(
        claim_token=token,
        claim_expires_at=now,
        token=token,
        now=now,
    )


def test_expired_claim_uses_inclusive_expiry_boundary() -> None:
    now = datetime.now(UTC)

    assert claim_is_expired(claim_expires_at=now, now=now)
    assert not claim_is_expired(claim_expires_at=now + timedelta(microseconds=1), now=now)
    assert not claim_is_expired(claim_expires_at=None, now=now)


def test_linear_retry_delay_preserves_distinct_caps() -> None:
    assert linear_retry_delay(
        attempts=2, step=timedelta(seconds=30), maximum_delay=timedelta(seconds=120)
    ) == timedelta(seconds=60)
    assert linear_retry_delay(
        attempts=5, step=timedelta(seconds=30), maximum_delay=timedelta(seconds=120)
    ) == timedelta(seconds=120)
    assert linear_retry_delay(
        attempts=5, step=timedelta(seconds=30), maximum_delay=timedelta(seconds=300)
    ) == timedelta(seconds=150)
