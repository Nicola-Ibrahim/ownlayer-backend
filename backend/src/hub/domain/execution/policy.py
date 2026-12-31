"""Shared rules for generation-fenced execution lifecycles."""

from datetime import timedelta

from hub.domain.errors import TransitionViolation


def require_current_generation(*, actual: int, expected: int, execution: str) -> None:
    if isinstance(expected, bool) or not isinstance(expected, int) or expected != actual:
        raise TransitionViolation(f"{execution} result belongs to a stale generation.")


def exponential_retry_delay(
    *, attempts: int, initial_delay: timedelta, maximum_delay: timedelta
) -> timedelta:
    delay = initial_delay
    for _ in range(attempts - 1):
        delay = min(delay * 2, maximum_delay)
        if delay == maximum_delay:
            break
    return delay


def linear_retry_delay(*, attempts: int, step: timedelta, maximum_delay: timedelta) -> timedelta:
    """Return the capped linear delay shared by infrastructure operations."""
    return min(step * attempts, maximum_delay)


"""Small execution rules shared by independently modeled domain aggregates."""
