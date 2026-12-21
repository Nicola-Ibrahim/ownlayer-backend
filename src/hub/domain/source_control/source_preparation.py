"""Durable, generation-fenced inspection of a connected repository revision."""

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.errors import DomainError
from hub.domain.execution.claim import claim_is_current, claim_is_expired
from hub.domain.execution.policy import linear_retry_delay

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")
_APPLICATION_MODULE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*\Z"
)
_REPOSITORY_PATH = re.compile(r"[A-Za-z0-9._/-]{1,255}\Z")
_APPLICATION_TYPES = frozenset({"fastapi", "unsupported", "unknown", "ambiguous"})
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


class SourcePreparationStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class SourceInspection:
    source_revision: SourceRevision
    archive_sha256: str
    expanded_size_bytes: int
    application_type: str
    detected_frameworks: tuple[str, ...]
    dockerfile_paths: tuple[str, ...]
    dependency_manifest_paths: tuple[str, ...]
    ci_workflow_paths: tuple[str, ...]
    deployment_configuration_paths: tuple[str, ...]
    warnings: tuple[str, ...]
    path_lists_truncated: bool
    manifest_scan_limited: bool
    application_module: str | None = None
    dependency_manifest_path: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.source_revision, SourceRevision)
            or not isinstance(self.archive_sha256, str)
            or not _SHA256.fullmatch(self.archive_sha256)
            or isinstance(self.expanded_size_bytes, bool)
            or not isinstance(self.expanded_size_bytes, int)
            or self.expanded_size_bytes < 0
            or self.application_type not in _APPLICATION_TYPES
            or any(
                not isinstance(items, tuple)
                or any(not isinstance(item, str) or not item or len(item) > 1024 for item in items)
                for items in (
                    self.detected_frameworks,
                    self.dockerfile_paths,
                    self.dependency_manifest_paths,
                    self.ci_workflow_paths,
                    self.deployment_configuration_paths,
                    self.warnings,
                )
            )
            or len(self.detected_frameworks) > 32
            or (
                self.dependency_manifest_path is not None
                and self.dependency_manifest_path not in self.dependency_manifest_paths
            )
            or any(
                len(items) > 50
                for items in (
                    self.dockerfile_paths,
                    self.dependency_manifest_paths,
                    self.ci_workflow_paths,
                    self.deployment_configuration_paths,
                )
            )
            or not isinstance(self.path_lists_truncated, bool)
            or not isinstance(self.manifest_scan_limited, bool)
            or (
                self.application_module is not None
                and (
                    not isinstance(self.application_module, str)
                    or not _APPLICATION_MODULE.fullmatch(self.application_module)
                )
            )
            or (
                self.dependency_manifest_path is not None
                and (
                    not isinstance(self.dependency_manifest_path, str)
                    or not _REPOSITORY_PATH.fullmatch(self.dependency_manifest_path)
                    or any(
                        part in {"", ".", ".."} for part in self.dependency_manifest_path.split("/")
                    )
                )
            )
        ):
            raise DomainError("ConnectedRepository source inspection is invalid.")


@dataclass(frozen=True, slots=True)
class SourcePreparation:
    id: UUID
    project_id: UUID
    repository_id: UUID
    requested_ref: str
    status: SourcePreparationStatus
    generation: int
    version: int
    attempts: int
    created_at: datetime
    next_attempt_at: datetime
    deadline_at: datetime
    claim_token: UUID | None = None
    claim_expires_at: datetime | None = None
    completed_at: datetime | None = None
    result: SourceInspection | None = None
    failure_code: str | None = None
    application_module: str | None = None
    dependency_manifest_path: str | None = None

    @classmethod
    def request(
        cls,
        *,
        preparation_id: UUID,
        project_id: UUID,
        repository_id: UUID,
        requested_ref: str,
        now: datetime,
        application_module: str | None = None,
        dependency_manifest_path: str | None = None,
    ) -> "SourcePreparation":
        _aware(now)
        if (
            any(
                not isinstance(value, UUID) for value in (preparation_id, project_id, repository_id)
            )
            or not isinstance(requested_ref, str)
            or not requested_ref
            or requested_ref != requested_ref.strip()
            or len(requested_ref) > 255
            or any(ord(char) < 32 or ord(char) == 127 for char in requested_ref)
            or (
                application_module is not None
                and (
                    not isinstance(application_module, str)
                    or not _APPLICATION_MODULE.fullmatch(application_module)
                )
            )
            or (
                dependency_manifest_path is not None
                and (
                    not isinstance(dependency_manifest_path, str)
                    or not _REPOSITORY_PATH.fullmatch(dependency_manifest_path)
                    or any(part in {"", ".", ".."} for part in dependency_manifest_path.split("/"))
                )
            )
        ):
            raise DomainError("Source preparation request is invalid.")
        return cls(
            preparation_id,
            project_id,
            repository_id,
            requested_ref,
            SourcePreparationStatus.PENDING,
            1,
            0,
            0,
            now,
            now,
            now + timedelta(minutes=30),
            application_module=application_module,
            dependency_manifest_path=dependency_manifest_path,
        )

    def __post_init__(self) -> None:
        if (
            any(
                not isinstance(value, UUID)
                for value in (self.id, self.project_id, self.repository_id)
            )
            or not isinstance(self.status, SourcePreparationStatus)
            or not isinstance(self.requested_ref, str)
            or not self.requested_ref
            or isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 1
            or isinstance(self.version, bool)
            or not isinstance(self.version, int)
            or self.version < 0
            or isinstance(self.attempts, bool)
            or not isinstance(self.attempts, int)
            or not 0 <= self.attempts <= 3
            or (
                self.application_module is not None
                and (
                    not isinstance(self.application_module, str)
                    or not _APPLICATION_MODULE.fullmatch(self.application_module)
                )
            )
            or (
                self.dependency_manifest_path is not None
                and (
                    not isinstance(self.dependency_manifest_path, str)
                    or not _REPOSITORY_PATH.fullmatch(self.dependency_manifest_path)
                    or any(
                        part in {"", ".", ".."} for part in self.dependency_manifest_path.split("/")
                    )
                )
            )
        ):
            raise DomainError("Source preparation state is invalid.")
        for value in (self.created_at, self.next_attempt_at, self.deadline_at):
            _aware(value)
        if self.deadline_at <= self.created_at:
            raise DomainError("Source preparation deadline is invalid.")
        if (self.claim_token is None) != (self.claim_expires_at is None):
            raise DomainError("Source preparation claim state is incomplete.")
        if self.claim_expires_at is not None:
            _aware(self.claim_expires_at)
        if (self.status is SourcePreparationStatus.RUNNING) != (self.claim_token is not None):
            raise DomainError("Source preparation claim state is inconsistent.")
        if (self.status is SourcePreparationStatus.SUCCEEDED) != (self.result is not None):
            raise DomainError("Source preparation result state is inconsistent.")
        if (self.status.value in _TERMINAL) != (self.completed_at is not None):
            raise DomainError("Source preparation completion state is inconsistent.")
        if self.completed_at is not None:
            _aware(self.completed_at)
        if self.failure_code is not None and not _ERROR_CODE.fullmatch(self.failure_code):
            raise DomainError("Source preparation failure code is invalid.")

    def claim(self, *, token: UUID, now: datetime, duration: timedelta) -> "SourcePreparation":
        _aware(now)
        expired_claim = self.status is SourcePreparationStatus.RUNNING and claim_is_expired(
            claim_expires_at=self.claim_expires_at, now=now
        )
        if (
            not isinstance(token, UUID)
            or not isinstance(duration, timedelta)
            or duration <= timedelta(0)
            or (self.status is not SourcePreparationStatus.PENDING and not expired_claim)
            or self.next_attempt_at > now
            or self.deadline_at <= now
            or self.attempts >= 3
        ):
            raise DomainError("Source preparation is not eligible to run.")
        return replace(
            self,
            status=SourcePreparationStatus.RUNNING,
            attempts=self.attempts + 1,
            version=self.version + 1,
            claim_token=token,
            claim_expires_at=now + duration,
            failure_code=None,
        )

    def succeed(
        self, *, token: UUID, now: datetime, result: SourceInspection
    ) -> "SourcePreparation":
        self._require_claim(token, now)
        if not isinstance(result, SourceInspection):
            raise DomainError("Source preparation result is invalid.")
        if (
            self.application_module is not None
            and result.application_module != self.application_module
            or (
                self.dependency_manifest_path is not None
                and result.dependency_manifest_path != self.dependency_manifest_path
            )
        ):
            raise DomainError(
                "Source inspection does not match the requested preparation settings."
            )
        return replace(
            self,
            status=SourcePreparationStatus.SUCCEEDED,
            version=self.version + 1,
            claim_token=None,
            claim_expires_at=None,
            completed_at=now,
            result=result,
            failure_code=None,
        )

    def fail(
        self, *, token: UUID, now: datetime, error_code: str, retryable: bool
    ) -> "SourcePreparation":
        self._require_claim(token, now)
        if not isinstance(error_code, str) or not _ERROR_CODE.fullmatch(error_code):
            raise DomainError("Source preparation failure code is invalid.")
        retry_at = now + linear_retry_delay(
            attempts=self.attempts,
            step=timedelta(seconds=30),
            maximum_delay=timedelta(seconds=300),
        )
        retry = retryable and self.attempts < 3 and retry_at < self.deadline_at
        return replace(
            self,
            status=SourcePreparationStatus.PENDING if retry else SourcePreparationStatus.FAILED,
            generation=self.generation + int(retry),
            version=self.version + 1,
            next_attempt_at=retry_at if retry else self.next_attempt_at,
            claim_token=None,
            claim_expires_at=None,
            completed_at=None if retry else now,
            failure_code=error_code,
        )

    def expire(self, *, now: datetime) -> "SourcePreparation":
        _aware(now)
        if self.status.value in _TERMINAL:
            return self
        if self.status is SourcePreparationStatus.RUNNING and (
            not claim_is_expired(claim_expires_at=self.claim_expires_at, now=now)
        ):
            raise DomainError("An active source preparation claim cannot expire yet.")
        if self.deadline_at > now and self.attempts < 3:
            raise DomainError("Source preparation is still eligible to run.")
        return replace(
            self,
            status=SourcePreparationStatus.FAILED,
            version=self.version + 1,
            claim_token=None,
            claim_expires_at=None,
            completed_at=now,
            failure_code="deadline_expired" if self.deadline_at <= now else "attempts_exhausted",
        )

    def _require_claim(self, token: UUID, now: datetime) -> None:
        _aware(now)
        if self.status is not SourcePreparationStatus.RUNNING or not claim_is_current(
            claim_token=self.claim_token,
            claim_expires_at=self.claim_expires_at,
            token=token,
            now=now,
        ):
            raise DomainError("Source preparation claim is no longer current.")


def _aware(value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("Source preparation timestamps must be timezone-aware.")
