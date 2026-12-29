"""Durable state transitions for customer VPS identity verification."""

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError
from hub.domain.execution.claim import claim_is_current, claim_is_expired
from hub.domain.execution.policy import linear_retry_delay

_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")


class ServerVerificationStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ServerVerificationOperation:
    id: UUID
    organization_id: UUID
    server_id: UUID
    expected_server_version: int
    status: ServerVerificationStatus
    attempts: int
    created_at: datetime
    next_attempt_at: datetime
    deadline_at: datetime
    dispatch_generation: int = 0
    execution_protocol: str = "v1"
    claim_token: UUID | None = None
    claim_expires_at: datetime | None = None
    completed_at: datetime | None = None
    error_code: str | None = None

    @classmethod
    def request(
        cls,
        *,
        operation_id: UUID,
        organization_id: UUID,
        server_id: UUID,
        expected_server_version: int,
        now: datetime,
        execution_protocol: str = "v1",
    ) -> "ServerVerificationOperation":
        _aware(now)
        if (
            not isinstance(operation_id, UUID)
            or not isinstance(organization_id, UUID)
            or not isinstance(server_id, UUID)
            or isinstance(expected_server_version, bool)
            or not isinstance(expected_server_version, int)
            or expected_server_version < 0
        ):
            raise DomainError("Server verification identity or version is invalid.")
        return cls(
            id=operation_id,
            organization_id=organization_id,
            server_id=server_id,
            expected_server_version=expected_server_version,
            status=ServerVerificationStatus.PENDING,
            attempts=0,
            created_at=now,
            next_attempt_at=now,
            deadline_at=now + timedelta(minutes=15),
            execution_protocol=execution_protocol,
        )

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, UUID)
            or not isinstance(self.organization_id, UUID)
            or not isinstance(self.server_id, UUID)
            or not isinstance(self.status, ServerVerificationStatus)
            or isinstance(self.expected_server_version, bool)
            or not isinstance(self.expected_server_version, int)
            or self.expected_server_version < 0
            or isinstance(self.attempts, bool)
            or not isinstance(self.attempts, int)
            or self.attempts < 0
            or self.attempts > 3
            or isinstance(self.dispatch_generation, bool)
            or not isinstance(self.dispatch_generation, int)
            or self.dispatch_generation < 0
            or not isinstance(self.execution_protocol, str)
            or self.execution_protocol not in {"v1", "v2"}
        ):
            raise DomainError("Server verification operation state is invalid.")
        _aware(self.created_at)
        _aware(self.next_attempt_at)
        _aware(self.deadline_at)
        if self.deadline_at <= self.created_at:
            raise DomainError("Server verification deadline is invalid.")
        if self.claim_token is not None and not isinstance(self.claim_token, UUID):
            raise DomainError("Server verification claim token is invalid.")
        if self.claim_expires_at is not None:
            _aware(self.claim_expires_at)
        if (self.claim_token is None) != (self.claim_expires_at is None):
            raise DomainError("Server verification claim state is incomplete.")
        if self.completed_at is not None:
            _aware(self.completed_at)
        if self.error_code is not None and not _ERROR_CODE.fullmatch(self.error_code):
            raise DomainError("Server verification error code is invalid.")
        terminal = self.status in {
            ServerVerificationStatus.SUCCEEDED,
            ServerVerificationStatus.FAILED,
            ServerVerificationStatus.CANCELLED,
        }
        if terminal != (self.completed_at is not None):
            raise DomainError("Server verification completion state is inconsistent.")
        if self.claim_token is not None and self.status is not ServerVerificationStatus.RUNNING:
            raise DomainError("Server verification claim state is inconsistent.")

    def claim(
        self, *, token: UUID, now: datetime, duration: timedelta
    ) -> "ServerVerificationOperation":
        _aware(now)
        if (
            not isinstance(token, UUID)
            or not isinstance(duration, timedelta)
            or duration <= timedelta(0)
        ):
            raise DomainError("Server verification claim is invalid.")
        reclaimable = self.status is ServerVerificationStatus.RUNNING and claim_is_expired(
            claim_expires_at=self.claim_expires_at, now=now
        )
        if self.status is not ServerVerificationStatus.PENDING and not reclaimable:
            raise DomainError("Server verification operation is not claimable.")
        if self.next_attempt_at > now or self.deadline_at <= now or self.attempts >= 3:
            raise DomainError("Server verification operation is not eligible to run.")
        return replace(
            self,
            status=ServerVerificationStatus.RUNNING,
            attempts=self.attempts + 1,
            claim_token=token,
            claim_expires_at=now + duration,
            error_code=None,
        )

    def succeed(self, *, token: UUID, now: datetime) -> "ServerVerificationOperation":
        self._require_claim(token, now)
        return replace(
            self,
            status=ServerVerificationStatus.SUCCEEDED,
            claim_token=None,
            claim_expires_at=None,
            completed_at=now,
            error_code=None,
        )

    def fail(
        self,
        *,
        token: UUID,
        now: datetime,
        error_code: str,
        retryable: bool,
    ) -> "ServerVerificationOperation":
        self._require_claim(token, now)
        if not isinstance(error_code, str) or not _ERROR_CODE.fullmatch(error_code):
            raise DomainError("Server verification error code is invalid.")
        retry_at = now + linear_retry_delay(
            attempts=self.attempts,
            step=timedelta(seconds=30),
            maximum_delay=timedelta(seconds=120),
        )
        can_retry = retryable and self.attempts < 3 and retry_at < self.deadline_at
        return replace(
            self,
            status=(
                ServerVerificationStatus.PENDING if can_retry else ServerVerificationStatus.FAILED
            ),
            next_attempt_at=retry_at if can_retry else self.next_attempt_at,
            claim_token=None,
            claim_expires_at=None,
            completed_at=None if can_retry else now,
            error_code=error_code,
            dispatch_generation=self.dispatch_generation + int(can_retry),
        )

    def cancel(self, *, now: datetime) -> "ServerVerificationOperation":
        _aware(now)
        if self.status in {
            ServerVerificationStatus.SUCCEEDED,
            ServerVerificationStatus.FAILED,
            ServerVerificationStatus.CANCELLED,
        }:
            return self
        return replace(
            self,
            status=ServerVerificationStatus.CANCELLED,
            claim_token=None,
            claim_expires_at=None,
            completed_at=now,
        )

    def apply_worker_result(
        self, *, outcome: str, attempt: int, now: datetime, error_code: str | None = None
    ) -> "ServerVerificationOperation":
        """Apply a fenced Worker outcome without making its lease a business credential."""
        _aware(now)
        if self.status in {
            ServerVerificationStatus.SUCCEEDED,
            ServerVerificationStatus.FAILED,
            ServerVerificationStatus.CANCELLED,
        }:
            if self.status.value == outcome and self.error_code == error_code:
                return self
            raise DomainError("Server verification already has a conflicting terminal result.")
        if outcome == "running":
            if attempt <= self.attempts:
                return self
            return replace(
                self,
                status=ServerVerificationStatus.RUNNING,
                claim_token=None,
                claim_expires_at=None,
                attempts=attempt,
                error_code=None,
            )
        if outcome == "retry_scheduled":
            if attempt < self.attempts:
                return self
            return replace(
                self,
                status=ServerVerificationStatus.PENDING,
                attempts=attempt,
                error_code=error_code,
            )
        if outcome not in {"succeeded", "failed"}:
            raise DomainError("Server verification outcome is invalid.")
        return replace(
            self,
            status=(
                ServerVerificationStatus.SUCCEEDED
                if outcome == "succeeded"
                else ServerVerificationStatus.FAILED
            ),
            claim_token=None,
            claim_expires_at=None,
            completed_at=now,
            error_code=error_code,
            attempts=max(self.attempts, attempt),
        )

    def expire(self, *, now: datetime) -> "ServerVerificationOperation":
        _aware(now)
        if self.status in {
            ServerVerificationStatus.SUCCEEDED,
            ServerVerificationStatus.FAILED,
            ServerVerificationStatus.CANCELLED,
        }:
            return self
        if self.status is ServerVerificationStatus.RUNNING and (
            not claim_is_expired(claim_expires_at=self.claim_expires_at, now=now)
        ):
            raise DomainError("An active server verification claim cannot expire yet.")
        if self.deadline_at > now and self.attempts < 3:
            raise DomainError("Server verification is still eligible to run.")
        return replace(
            self,
            status=ServerVerificationStatus.FAILED,
            claim_token=None,
            claim_expires_at=None,
            completed_at=now,
            error_code=("deadline_expired" if self.deadline_at <= now else "attempts_exhausted"),
        )

    def rearm(self, *, now: datetime) -> "ServerVerificationOperation":
        _aware(now)
        if self.status is ServerVerificationStatus.RUNNING and (
            not claim_is_expired(claim_expires_at=self.claim_expires_at, now=now)
        ):
            raise DomainError("An active server verification claim cannot be rearmed.")
        if (
            self.status not in {ServerVerificationStatus.PENDING, ServerVerificationStatus.RUNNING}
            or self.deadline_at <= now
            or self.attempts >= 3
        ):
            raise DomainError("Server verification is not recoverable.")
        return replace(
            self,
            status=ServerVerificationStatus.PENDING,
            next_attempt_at=now,
            dispatch_generation=self.dispatch_generation + 1,
            claim_token=None,
            claim_expires_at=None,
        )

    def _require_claim(self, token: UUID, now: datetime) -> None:
        _aware(now)
        if self.status is not ServerVerificationStatus.RUNNING or not claim_is_current(
            claim_token=self.claim_token,
            claim_expires_at=self.claim_expires_at,
            token=token,
            now=now,
        ):
            raise DomainError("Server verification claim is no longer current.")


def _aware(value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("Server verification timestamps must be timezone-aware.")
