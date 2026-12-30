"""Backend-owned business state for customer VPS verification."""

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError

_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")
_OUTCOMES = frozenset({"running", "retry_scheduled", "succeeded", "failed"})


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
    deadline_at: datetime
    dispatch_generation: int = 0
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
            deadline_at=now + timedelta(minutes=15),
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
            or not 0 <= self.attempts <= 3
            or isinstance(self.dispatch_generation, bool)
            or not isinstance(self.dispatch_generation, int)
            or self.dispatch_generation < 0
        ):
            raise DomainError("Server verification operation state is invalid.")
        _aware(self.created_at)
        _aware(self.deadline_at)
        if self.deadline_at <= self.created_at:
            raise DomainError("Server verification deadline is invalid.")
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
            completed_at=now,
        )

    def apply_worker_result(
        self, *, outcome: str, attempt: int, now: datetime, error_code: str | None = None
    ) -> "ServerVerificationOperation":
        """Project a generation-fenced Worker result into business-visible state."""
        _aware(now)
        if (
            not isinstance(outcome, str)
            or outcome not in _OUTCOMES
            or isinstance(attempt, bool)
            or not isinstance(attempt, int)
            or not 0 <= attempt <= 3
            or (
                error_code is not None
                and (not isinstance(error_code, str) or not _ERROR_CODE.fullmatch(error_code))
            )
        ):
            raise DomainError("Server verification result is invalid.")
        terminal = self.status in {
            ServerVerificationStatus.SUCCEEDED,
            ServerVerificationStatus.FAILED,
            ServerVerificationStatus.CANCELLED,
        }
        if terminal:
            if (
                self.status.value == outcome
                and self.attempts == attempt
                and self.error_code == error_code
            ):
                return self
            raise DomainError("Server verification already has a conflicting terminal result.")
        if outcome == "running":
            if attempt <= self.attempts:
                return self
            return replace(
                self,
                status=ServerVerificationStatus.RUNNING,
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
        return replace(
            self,
            status=(
                ServerVerificationStatus.SUCCEEDED
                if outcome == "succeeded"
                else ServerVerificationStatus.FAILED
            ),
            completed_at=now,
            error_code=error_code,
            attempts=max(self.attempts, attempt),
        )


def _aware(value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("Server verification timestamps must be timezone-aware.")
