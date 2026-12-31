"""Durable resource operation behavior and retry policy."""

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from hub.domain.errors import DomainError, TransitionViolation

OperationAction = Literal["provision", "delete", "reconcile"]
OperationStatus = Literal["pending", "running", "succeeded", "failed", "cancelled"]
_ACTIONS = ("provision", "delete", "reconcile")
_STATUSES = ("pending", "running", "succeeded", "failed", "cancelled")
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")


def _require_aware(value: datetime, field: str) -> None:
    if not isinstance(value, datetime):
        raise DomainError(f"Operation {field} must be a datetime.")
    if value.tzinfo is None or value.utcoffset() is None:
        raise DomainError(f"Operation {field} must be timezone-aware.")


@dataclass(frozen=True, slots=True)
class DeletionResolution:
    operation: ResourceOperation
    confirmed: bool
    error_code: str | None


@dataclass(frozen=True, slots=True)
class ResourceOperation:
    id: UUID
    resource_id: UUID
    resource_generation: int
    action: OperationAction
    status: OperationStatus
    attempts: int
    next_attempt_at: datetime
    deadline_at: datetime
    claim_token: UUID | None = None
    claim_expires_at: datetime | None = None
    heartbeat_at: datetime | None = None
    provider_outcome_uncertain: bool = False
    error_code: str | None = None
    completed_at: datetime | None = None

    @classmethod
    def deletion_requested(
        cls, *, operation_id: UUID, resource_id: UUID, generation: int, now: datetime
    ) -> ResourceOperation:
        return cls(
            id=operation_id,
            resource_id=resource_id,
            resource_generation=generation,
            action="delete",
            status="pending",
            attempts=0,
            next_attempt_at=now,
            deadline_at=now + timedelta(days=1),
        )

    @classmethod
    def provisioning_requested(
        cls,
        *,
        operation_id: UUID,
        resource_id: UUID,
        generation: int,
        now: datetime,
        timeout: timedelta = timedelta(minutes=5),
    ) -> ResourceOperation:
        if (
            not isinstance(timeout, timedelta)
            or timeout < timedelta(minutes=5)
            or timeout > timedelta(hours=2)
        ):
            raise DomainError("Provisioning operation timeout is invalid.")
        return cls(
            id=operation_id,
            resource_id=resource_id,
            resource_generation=generation,
            action="provision",
            status="pending",
            attempts=0,
            next_attempt_at=now,
            deadline_at=now + timeout,
        )

    @classmethod
    def reconciliation_requested(
        cls, *, operation_id: UUID, resource_id: UUID, generation: int, now: datetime
    ) -> ResourceOperation:
        return cls(
            id=operation_id,
            resource_id=resource_id,
            resource_generation=generation,
            action="reconcile",
            status="pending",
            attempts=0,
            next_attempt_at=now,
            deadline_at=now + timedelta(minutes=5),
        )

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, UUID)
            or not isinstance(self.resource_id, UUID)
            or (self.claim_token is not None and not isinstance(self.claim_token, UUID))
        ):
            raise DomainError("Operation identities and claim token must be UUIDs.")
        if (
            not isinstance(self.action, str)
            or self.action not in _ACTIONS
            or not isinstance(self.status, str)
            or self.status not in _STATUSES
        ):
            raise DomainError("Operation action or status is invalid.")
        if (
            isinstance(self.resource_generation, bool)
            or not isinstance(self.resource_generation, int)
            or self.resource_generation < 1
            or isinstance(self.attempts, bool)
            or not isinstance(self.attempts, int)
            or self.attempts < 0
        ):
            raise DomainError("Operation revision and attempt count are invalid.")
        _require_aware(self.next_attempt_at, "next-attempt time")
        _require_aware(self.deadline_at, "deadline")
        for field, timestamp in (
            ("claim expiry", self.claim_expires_at),
            ("heartbeat", self.heartbeat_at),
            ("completion", self.completed_at),
        ):
            if timestamp is not None:
                _require_aware(timestamp, field)
        has_claim_data = (
            self.claim_token is not None,
            self.claim_expires_at is not None,
            self.heartbeat_at is not None,
        )
        if any(has_claim_data) and not all(has_claim_data):
            raise DomainError("Operation claim metadata must be complete.")
        if not isinstance(self.provider_outcome_uncertain, bool):
            raise DomainError("Operation provider uncertainty state is invalid.")
        if self.error_code is not None and (
            not isinstance(self.error_code, str) or not _ERROR_CODE.fullmatch(self.error_code)
        ):
            raise DomainError("Operation error code is invalid.")
        if self.status == "running":
            if (
                self.claim_token is None
                or self.claim_expires_at is None
                or self.heartbeat_at is None
                or self.attempts < 1
                or self.completed_at is not None
                or self.claim_expires_at <= self.heartbeat_at
                or self.heartbeat_at < self.next_attempt_at
            ):
                raise DomainError("A running operation requires a valid active claim.")
        elif self.status == "pending" and any(has_claim_data):
            raise DomainError("A pending operation cannot retain an active claim.")
        elif self.status in {"succeeded", "failed", "cancelled"}:
            if self.completed_at is None:
                raise DomainError("A completed operation requires a completion time.")
            if self.heartbeat_at is not None and self.completed_at < self.heartbeat_at:
                raise DomainError("Operation cannot complete before its last heartbeat.")
            if self.status == "failed" and self.error_code is None:
                raise DomainError("A failed operation requires an error code.")
            if self.status == "succeeded" and (
                self.error_code is not None or self.provider_outcome_uncertain
            ):
                raise DomainError("A successful operation cannot retain failure or uncertainty.")
        elif self.completed_at is not None:
            raise DomainError("A pending operation cannot have a completion time.")

    def is_due(self, now: datetime) -> bool:
        _require_aware(now, "current time")
        if self.status == "pending":
            return self.next_attempt_at <= now
        return (
            self.status == "running"
            and self.claim_expires_at is not None
            and self.claim_expires_at <= now
        )

    def can_initialize_credentials(self, *, resource_status: str) -> bool:
        return (
            self.action == "provision"
            and self.attempts == 0
            and resource_status in {"pending", "provisioning"}
        )

    def expire_before_execution(self, now: datetime) -> ResourceOperation:
        _require_aware(now, "current time")
        if self.action == "delete" or self.status != "pending" or now < self.deadline_at:
            raise TransitionViolation("Operation is not eligible for deadline expiration.")
        return replace(
            self,
            status="failed",
            error_code="deadline_exceeded",
            completed_at=now,
        )

    def requeue_reconciliation(self, now: datetime) -> ResourceOperation:
        if self.action != "reconcile" or self.status not in {"succeeded", "failed"}:
            raise TransitionViolation("Only a completed reconciliation can be requeued.")
        _require_aware(now, "current time")
        if self.completed_at is not None and now < self.completed_at:
            raise DomainError("Reconciliation cannot be requeued before it completed.")
        return replace(
            self,
            status="pending",
            next_attempt_at=now,
            deadline_at=now + timedelta(minutes=5),
            error_code=None,
            completed_at=None,
            claim_token=None,
            claim_expires_at=None,
            heartbeat_at=None,
        )

    def claim(self, *, token: UUID, now: datetime, duration: timedelta) -> ResourceOperation:
        if (
            not isinstance(token, UUID)
            or not isinstance(duration, timedelta)
            or duration <= timedelta(0)
            or not self.is_due(now)
        ):
            raise TransitionViolation("Operation is not due for execution.")
        if self.action != "delete" and now >= self.deadline_at:
            raise TransitionViolation("Operation deadline has expired.")
        return replace(
            self,
            status="running",
            attempts=self.attempts + 1,
            claim_token=token,
            claim_expires_at=now + duration,
            heartbeat_at=now,
            provider_outcome_uncertain=(
                True if self.action in {"provision", "delete"} else self.provider_outcome_uncertain
            ),
            completed_at=None,
        )

    def heartbeat(self, *, token: UUID, now: datetime, duration: timedelta) -> ResourceOperation:
        _require_aware(now, "heartbeat time")
        if (
            not isinstance(duration, timedelta)
            or duration <= timedelta(0)
            or self.status != "running"
            or self.claim_token != token
            or self.claim_expires_at is None
            or self.claim_expires_at <= now
            or (self.action != "delete" and now >= self.deadline_at)
            or (self.heartbeat_at is not None and now < self.heartbeat_at)
        ):
            raise TransitionViolation("Operation claim is no longer active.")
        claim_expires_at = now + duration
        if self.action != "delete":
            claim_expires_at = min(claim_expires_at, self.deadline_at)
        return replace(self, heartbeat_at=now, claim_expires_at=claim_expires_at)

    def complete(self, *, token: UUID, now: datetime) -> ResourceOperation:
        self._require_active_claim(token, now)
        return replace(
            self,
            status="succeeded",
            provider_outcome_uncertain=False,
            completed_at=now,
            error_code=None,
        )

    def complete_from_worker(self, *, now: datetime, attempt: int) -> ResourceOperation:
        """Record an authoritative Worker result without importing its claim model."""
        _require_aware(now, "result time")
        self._require_worker_result(attempt)
        return replace(
            self,
            status="succeeded",
            attempts=attempt,
            claim_token=None,
            claim_expires_at=None,
            heartbeat_at=None,
            provider_outcome_uncertain=False,
            completed_at=now,
            error_code=None,
        )

    def fail_from_worker(
        self,
        *,
        now: datetime,
        attempt: int,
        error_code: str,
        uncertain: bool,
    ) -> ResourceOperation:
        _require_aware(now, "result time")
        self._require_worker_result(attempt)
        if not isinstance(error_code, str) or not _ERROR_CODE.fullmatch(error_code):
            raise DomainError("Operation error code is invalid.")
        if not isinstance(uncertain, bool):
            raise DomainError("Provider uncertainty state is invalid.")
        return replace(
            self,
            status="failed",
            attempts=attempt,
            claim_token=None,
            claim_expires_at=None,
            heartbeat_at=None,
            provider_outcome_uncertain=uncertain,
            completed_at=now,
            error_code=error_code,
        )

    def _require_worker_result(self, attempt: int) -> None:
        if (
            self.status not in {"pending", "running"}
            or isinstance(attempt, bool)
            or not isinstance(attempt, int)
            or attempt < max(1, self.attempts)
        ):
            raise TransitionViolation("Worker result does not match an active operation.")

    def reject_before_execution(self, *, now: datetime, error_code: str) -> ResourceOperation:
        _require_aware(now, "rejection time")
        expired_claim = (
            self.status == "running"
            and self.claim_expires_at is not None
            and self.claim_expires_at <= now
        )
        if self.status != "pending" and not expired_claim:
            raise TransitionViolation(
                "Only pending or lease-expired operations can be rejected before execution."
            )
        if self.status == "pending" and self.next_attempt_at > now:
            raise TransitionViolation("A future operation cannot be rejected before execution.")
        if not isinstance(error_code, str) or not _ERROR_CODE.fullmatch(error_code):
            raise DomainError("Operation error code is invalid.")
        return replace(
            self,
            status="failed",
            error_code=error_code,
            completed_at=now,
            claim_token=None,
            claim_expires_at=None,
            heartbeat_at=None,
        )

    def expire_after_claim(self, now: datetime) -> ResourceOperation:
        """Fail a lease-expired execution whose deadline has elapsed.

        A prior provider call may have completed before its worker lost the lease,
        so retain the uncertainty marker for resource cleanup and reconciliation.
        """
        _require_aware(now, "current time")
        if (
            self.action == "delete"
            or self.status != "running"
            or self.claim_expires_at is None
            or self.claim_expires_at > now
            or now < self.deadline_at
        ):
            raise TransitionViolation("Operation is not eligible for deadline expiration.")
        return replace(
            self,
            status="failed",
            error_code="deadline_exceeded",
            completed_at=now,
            claim_token=None,
            claim_expires_at=None,
            heartbeat_at=None,
        )

    def defer(
        self, *, token: UUID, now: datetime, delay: timedelta, error_code: str
    ) -> ResourceOperation:
        if not isinstance(delay, timedelta) or delay <= timedelta(0):
            raise TransitionViolation("Only a running operation can be deferred.")
        self._require_active_claim(token, now)
        return replace(
            self,
            status="pending",
            next_attempt_at=now + delay,
            error_code=error_code,
            completed_at=None,
            claim_token=None,
            claim_expires_at=None,
            heartbeat_at=None,
        )

    def resolve_deletion(
        self,
        *,
        token: UUID,
        now: datetime,
        provider_absent: bool,
        outstanding_provider_operation: bool,
    ) -> DeletionResolution:
        if self.action != "delete":
            raise TransitionViolation("Only a running deletion can resolve provider cleanup.")
        if not isinstance(provider_absent, bool) or not isinstance(
            outstanding_provider_operation, bool
        ):
            raise DomainError("Deletion provider observations must be boolean facts.")
        self._require_active_claim(token, now)
        if provider_absent and not outstanding_provider_operation:
            return DeletionResolution(self.complete(token=token, now=now), True, None)
        error_code = (
            "provider_outcome_unknown" if outstanding_provider_operation else "cleanup_incomplete"
        )
        return DeletionResolution(
            self.defer(
                token=token,
                now=now,
                delay=timedelta(seconds=15),
                error_code=error_code,
            ),
            False,
            error_code,
        )

    def cancel(
        self, now: datetime, *, provider_outcome_uncertain: bool | None = None
    ) -> ResourceOperation:
        _require_aware(now, "cancellation time")
        if provider_outcome_uncertain is not None and not isinstance(
            provider_outcome_uncertain, bool
        ):
            raise DomainError("Provider uncertainty state is invalid.")
        if self.status in {"succeeded", "failed", "cancelled"}:
            return self
        if self.heartbeat_at is not None and now < self.heartbeat_at:
            raise DomainError("Operation cannot be cancelled before its latest heartbeat.")
        uncertain = (
            self.provider_outcome_uncertain
            if provider_outcome_uncertain is None
            else provider_outcome_uncertain
        )
        return replace(
            self,
            status="cancelled",
            provider_outcome_uncertain=uncertain,
            completed_at=now,
        )

    def resolve_provider_uncertainty(self, now: datetime) -> ResourceOperation:
        """Clear a completed provision's uncertainty after owned absence is confirmed."""
        _require_aware(now, "provider resolution time")
        if (
            self.action != "provision"
            or self.status not in {"failed", "cancelled"}
            or not self.provider_outcome_uncertain
            or self.completed_at is None
            or now < self.completed_at
        ):
            raise TransitionViolation("Operation has no resolvable provider uncertainty.")
        return replace(self, provider_outcome_uncertain=False)

    def requeue(self, now: datetime) -> ResourceOperation:
        _require_aware(now, "requeue time")
        if self.status not in {"failed", "cancelled"}:
            raise TransitionViolation("Only a failed or cancelled operation can be requeued.")
        if self.completed_at is not None and now < self.completed_at:
            raise DomainError("Operation cannot be requeued before it completed.")
        if self.action != "delete" and now >= self.deadline_at:
            raise TransitionViolation("An operation cannot be requeued after its deadline.")
        return replace(
            self,
            status="pending",
            next_attempt_at=now,
            claim_token=None,
            claim_expires_at=None,
            heartbeat_at=None,
            error_code=None,
            completed_at=None,
        )

    def fail(
        self,
        *,
        token: UUID,
        now: datetime,
        error_code: str,
        uncertain: bool,
        retry_policy: OperationRetryPolicy,
    ) -> ResourceOperation:
        self._require_active_claim(token, now)
        return retry_policy.after_failure(self, now, error_code, uncertain)

    def _require_active_claim(self, token: UUID, now: datetime) -> None:
        _require_aware(now, "current time")
        if (
            self.status != "running"
            or self.claim_token != token
            or self.claim_expires_at is None
            or self.claim_expires_at <= now
            or (self.action != "delete" and now >= self.deadline_at)
            or (self.heartbeat_at is not None and now < self.heartbeat_at)
        ):
            raise TransitionViolation("Operation claim is no longer active.")


@dataclass(frozen=True, slots=True)
class OperationRetryPolicy:
    """Retry schedule for durable provider work, independent of persistence."""

    provision_max_attempts: int = 5
    provision_max_delay_seconds: int = 30
    deletion_max_delay_seconds: int = 60

    def __post_init__(self) -> None:
        if (
            any(
                isinstance(value, bool) or not isinstance(value, int)
                for value in (
                    self.provision_max_attempts,
                    self.provision_max_delay_seconds,
                    self.deletion_max_delay_seconds,
                )
            )
            or min(
                self.provision_max_attempts,
                self.provision_max_delay_seconds,
                self.deletion_max_delay_seconds,
            )
            < 1
        ):
            raise DomainError("Operation retry policy values must be positive.")

    def after_failure(
        self, operation: ResourceOperation, now: datetime, error_code: str, uncertain: bool
    ) -> ResourceOperation:
        _require_aware(now, "current time")
        if operation.status != "running":
            raise TransitionViolation("Only a running operation can apply its retry policy.")
        if not isinstance(uncertain, bool):
            raise DomainError("Provider uncertainty state is invalid.")
        if operation.action == "reconcile":
            retry, delay = False, 0
        elif operation.action == "delete":
            retry = True
            delay = min(self.deletion_max_delay_seconds, 2 ** min(operation.attempts, 5))
        else:
            delay = min(self.provision_max_delay_seconds, 2**operation.attempts)
            next_attempt_at = now + timedelta(seconds=delay)
            retry = (
                operation.attempts < self.provision_max_attempts
                and next_attempt_at < operation.deadline_at
            )
        return replace(
            operation,
            status="pending" if retry else "failed",
            next_attempt_at=now + timedelta(seconds=delay) if retry else operation.next_attempt_at,
            provider_outcome_uncertain=operation.provider_outcome_uncertain or uncertain,
            error_code=error_code,
            completed_at=None if retry else now,
            claim_token=None if retry else operation.claim_token,
            claim_expires_at=None if retry else operation.claim_expires_at,
            heartbeat_at=None if retry else operation.heartbeat_at,
        )
