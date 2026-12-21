"""Durable lifecycle for configuring the approved customer VPS runtime."""

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError
from hub.domain.execution.claim import claim_is_current, claim_is_expired
from hub.domain.execution.policy import linear_retry_delay

_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")
_ED25519_PUBLIC_KEY = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: [^\r\n]{1,100})?\Z")
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


class ServerConfigurationStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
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
    claim_token: UUID | None = None
    claim_expires_at: datetime | None = None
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
    ) -> "ServerConfigurationOperation":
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
        if self.claim_token is not None and not isinstance(self.claim_token, UUID):
            raise DomainError("Server configuration claim token is invalid.")
        if self.claim_expires_at is not None:
            _aware(self.claim_expires_at)
        if (self.claim_token is None) != (self.claim_expires_at is None):
            raise DomainError("Server configuration claim state is incomplete.")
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
        if (self.status is ServerConfigurationStatus.RUNNING) != (self.claim_token is not None):
            raise DomainError("Server configuration claim state is inconsistent.")

    def claim(
        self, *, token: UUID, now: datetime, duration: timedelta
    ) -> "ServerConfigurationOperation":
        _aware(now)
        reclaimable = self.status is ServerConfigurationStatus.RUNNING and claim_is_expired(
            claim_expires_at=self.claim_expires_at, now=now
        )
        if (
            not isinstance(token, UUID)
            or not isinstance(duration, timedelta)
            or duration <= timedelta(0)
            or (self.status is not ServerConfigurationStatus.PENDING and not reclaimable)
            or self.next_attempt_at > now
            or self.deadline_at <= now
            or self.attempts >= 3
        ):
            raise DomainError("Server configuration operation is not eligible to run.")
        return replace(
            self,
            status=ServerConfigurationStatus.RUNNING,
            attempts=self.attempts + 1,
            claim_token=token,
            claim_expires_at=now + duration,
            error_code=None,
        )

    def succeed(self, *, token: UUID, now: datetime) -> "ServerConfigurationOperation":
        self._require_claim(token, now)
        return replace(
            self,
            status=ServerConfigurationStatus.SUCCEEDED,
            claim_token=None,
            claim_expires_at=None,
            completed_at=now,
            error_code=None,
        )

    def fail(
        self, *, token: UUID, now: datetime, error_code: str, retryable: bool
    ) -> "ServerConfigurationOperation":
        self._require_claim(token, now)
        if not isinstance(error_code, str) or not _ERROR_CODE.fullmatch(error_code):
            raise DomainError("Server configuration error code is invalid.")
        retry_at = now + linear_retry_delay(
            attempts=self.attempts,
            step=timedelta(seconds=30),
            maximum_delay=timedelta(seconds=120),
        )
        can_retry = retryable and self.attempts < 3 and retry_at < self.deadline_at
        return replace(
            self,
            status=(
                ServerConfigurationStatus.PENDING if can_retry else ServerConfigurationStatus.FAILED
            ),
            next_attempt_at=retry_at if can_retry else self.next_attempt_at,
            claim_token=None,
            claim_expires_at=None,
            completed_at=None if can_retry else now,
            error_code=error_code,
            dispatch_generation=self.dispatch_generation + int(can_retry),
        )

    def cancel(self, *, now: datetime) -> "ServerConfigurationOperation":
        _aware(now)
        if self.status.value in _TERMINAL:
            return self
        return replace(
            self,
            status=ServerConfigurationStatus.CANCELLED,
            claim_token=None,
            claim_expires_at=None,
            completed_at=now,
        )

    def expire(self, *, now: datetime) -> "ServerConfigurationOperation":
        _aware(now)
        if self.status.value in _TERMINAL:
            return self
        if self.status is ServerConfigurationStatus.RUNNING and (
            not claim_is_expired(claim_expires_at=self.claim_expires_at, now=now)
        ):
            raise DomainError("An active server configuration claim cannot expire yet.")
        if self.deadline_at > now and self.attempts < 3:
            raise DomainError("Server configuration is still eligible to run.")
        return replace(
            self,
            status=ServerConfigurationStatus.FAILED,
            claim_token=None,
            claim_expires_at=None,
            completed_at=now,
            error_code="deadline_expired" if self.deadline_at <= now else "attempts_exhausted",
        )

    def rearm(self, *, now: datetime) -> "ServerConfigurationOperation":
        _aware(now)
        if self.status is ServerConfigurationStatus.RUNNING and (
            not claim_is_expired(claim_expires_at=self.claim_expires_at, now=now)
        ):
            raise DomainError("An active server configuration claim cannot be rearmed.")
        if (
            self.status
            not in {ServerConfigurationStatus.PENDING, ServerConfigurationStatus.RUNNING}
            or self.deadline_at <= now
            or self.attempts >= 3
        ):
            raise DomainError("Server configuration is not recoverable.")
        return replace(
            self,
            status=ServerConfigurationStatus.PENDING,
            next_attempt_at=now,
            dispatch_generation=self.dispatch_generation + 1,
            claim_token=None,
            claim_expires_at=None,
        )

    def _require_claim(self, token: UUID, now: datetime) -> None:
        _aware(now)
        if self.status is not ServerConfigurationStatus.RUNNING or not claim_is_current(
            claim_token=self.claim_token,
            claim_expires_at=self.claim_expires_at,
            token=token,
            now=now,
        ):
            raise DomainError("Server configuration claim is no longer current.")


def _aware(value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("Server configuration timestamps must be timezone-aware.")
