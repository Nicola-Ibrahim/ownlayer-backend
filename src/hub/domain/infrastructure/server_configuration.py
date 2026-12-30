"""Durable lifecycle for configuring the approved customer VPS runtime."""

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError
from hub.domain.execution.policy import linear_retry_delay

_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")
_ED25519_PUBLIC_KEY = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: [^\r\n]{1,100})?\Z")
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


class ServerConfigurationStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ServerConfigurationOperation:
    id: UUID
    organization_id: UUID
    server_id: UUID
    expected_server_version: int
    status: ServerConfigurationStatus
    attempts: int
    created_at: datetime
    next_attempt_at: datetime
    deadline_at: datetime
    dispatch_generation: int = 0
    completed_at: datetime | None = None
    error_code: str | None = None
    deployment_public_key: str | None = None

    @classmethod
    def request(
        cls,
        *,
        operation_id: UUID,
        organization_id: UUID,
        server_id: UUID,
        expected_server_version: int,
        now: datetime,
        deployment_public_key: str | None = None,
    ) -> ServerConfigurationOperation:
        _aware(now)
        if (
            not isinstance(operation_id, UUID)
            or not isinstance(organization_id, UUID)
            or not isinstance(server_id, UUID)
            or isinstance(expected_server_version, bool)
            or not isinstance(expected_server_version, int)
            or expected_server_version < 0
        ):
            raise DomainError("Server configuration identity or version is invalid.")
        return cls(
            operation_id,
            organization_id,
            server_id,
            expected_server_version,
            ServerConfigurationStatus.PENDING,
            0,
            now,
            now,
            now + timedelta(hours=2),
            deployment_public_key=deployment_public_key,
        )

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, UUID)
            or not isinstance(self.organization_id, UUID)
            or not isinstance(self.server_id, UUID)
            or not isinstance(self.status, ServerConfigurationStatus)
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
            raise DomainError("Server configuration operation state is invalid.")
        for value in (self.created_at, self.next_attempt_at, self.deadline_at):
            _aware(value)
        if self.deadline_at <= self.created_at:
            raise DomainError("Server configuration deadline is invalid.")
        if self.completed_at is not None:
            _aware(self.completed_at)
        if self.error_code is not None and not _ERROR_CODE.fullmatch(self.error_code):
            raise DomainError("Server configuration error code is invalid.")
        if self.deployment_public_key is not None and (
            not isinstance(self.deployment_public_key, str)
            or len(self.deployment_public_key) > 512
            or not _ED25519_PUBLIC_KEY.fullmatch(self.deployment_public_key)
        ):
            raise DomainError("Server deployment public key is invalid.")
        if (self.status.value in _TERMINAL) != (self.completed_at is not None):
            raise DomainError("Server configuration completion state is inconsistent.")

    def cancel(self, *, now: datetime) -> ServerConfigurationOperation:
        _aware(now)
        if self.status.value in _TERMINAL:
            return self
        return replace(
            self,
            status=ServerConfigurationStatus.CANCELLED,
            completed_at=now,
        )

    def apply_worker_result(
        self,
        *,
        generation: int,
        expected_server_version: int,
        attempt: int,
        outcome: str,
        error_code: str | None,
        now: datetime,
    ) -> ServerConfigurationOperation:
        """Apply a Worker observation after Backend generation and server fencing."""
        _aware(now)
        if (
            generation != self.dispatch_generation
            or expected_server_version != self.expected_server_version
            or isinstance(attempt, bool)
            or not isinstance(attempt, int)
            or not 0 <= attempt <= 3
            or now < self.created_at
        ):
            raise DomainError("Server configuration Worker result is stale or invalid.")
        if self.status in {
            ServerConfigurationStatus.SUCCEEDED,
            ServerConfigurationStatus.FAILED,
            ServerConfigurationStatus.CANCELLED,
        }:
            return self
        if self.status is not ServerConfigurationStatus.PENDING:
            raise DomainError("Server configuration result has no pending operation.")
        if outcome not in {"retry_scheduled", "succeeded", "failed"}:
            raise DomainError("Server configuration Worker outcome is invalid.")
        if outcome in {"retry_scheduled", "failed"} and (
            error_code is None or not _ERROR_CODE.fullmatch(error_code)
        ):
            raise DomainError("Server configuration Worker error code is invalid.")
        if outcome == "succeeded" and error_code is not None:
            raise DomainError("Successful server configuration cannot have an error code.")
        if attempt < self.attempts:
            raise DomainError("Server configuration Worker result attempt is stale.")
        if outcome == "retry_scheduled":
            delay = linear_retry_delay(
                attempts=attempt,
                step=timedelta(seconds=30),
                maximum_delay=timedelta(seconds=120),
            )
            retry_at = now + delay
            if attempt >= 3 or retry_at >= self.deadline_at:
                outcome = "failed"
                error_code = "attempts_exhausted" if attempt >= 3 else "deadline_expired"
            else:
                return replace(
                    self,
                    status=ServerConfigurationStatus.PENDING,
                    attempts=attempt,
                    next_attempt_at=retry_at,
                    error_code=error_code,
                )
        return replace(
            self,
            status=(
                ServerConfigurationStatus.SUCCEEDED
                if outcome == "succeeded"
                else ServerConfigurationStatus.FAILED
            ),
            attempts=attempt,
            completed_at=now,
            error_code=error_code,
        )


def _aware(value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("Server configuration timestamps must be timezone-aware.")
