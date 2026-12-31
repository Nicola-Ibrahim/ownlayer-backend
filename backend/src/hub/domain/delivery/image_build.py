"""ImageBuild aggregate for immutable, generation-fenced image builds."""

import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal
from uuid import UUID

from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import DeploymentSpecification
from hub.domain.errors import DomainError, ResourceQuotaExceeded, TransitionViolation
from hub.domain.execution.policy import exponential_retry_delay, require_current_generation
from hub.domain.resources.target import InfrastructureTarget, TargetCapability

_CONFIGURATION_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_SUPPORTED_ARCHITECTURES = frozenset({"linux_amd64", "linux_arm64"})
_FAILURE_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")


def _validate_repository_path(value: str, field: str, *, allow_dot: bool = False) -> None:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 255
        or "\\" in value
        or ":" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or value.startswith("/")
        or value.endswith("/")
        or any(part in {"", ".."} for part in value.split("/"))
        or (value == "." and not allow_dot)
        or (value != "." and any(part == "." for part in value.split("/")))
    ):
        raise DomainError(f"Build {field} must be a safe repository-relative path.")


def image_build_configuration_digest(
    *,
    dockerfile_path: str,
    build_context: str,
    architecture: str,
    service_id: UUID | None = None,
    service_configuration_revision: int | None = None,
) -> str:
    _validate_repository_path(dockerfile_path, "Dockerfile path")
    _validate_repository_path(build_context, "build context", allow_dot=True)
    if build_context != "." and not dockerfile_path.startswith(build_context + "/"):
        raise DomainError("Build Dockerfile must be inside its build context.")
    if not isinstance(architecture, str) or architecture not in _SUPPORTED_ARCHITECTURES:
        raise DomainError("Build architecture is unsupported.")
    if (service_id is None) != (service_configuration_revision is None):
        raise DomainError("Build service configuration identity is incomplete.")
    configuration: dict[str, object] = {
        "architecture": architecture,
        "build_context": build_context,
        "dockerfile_path": dockerfile_path,
        "version": 1,
    }
    if service_id is not None:
        if (
            not isinstance(service_id, UUID)
            or isinstance(service_configuration_revision, bool)
            or not isinstance(service_configuration_revision, int)
            or service_configuration_revision < 1
        ):
            raise DomainError("Build service configuration identity is invalid.")
        configuration["service_id"] = str(service_id)
        configuration["service_configuration_revision"] = service_configuration_revision
    canonical = json.dumps(configuration, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _aware(value: datetime, field: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError(f"Build {field} must be a timezone-aware datetime.")


class ImageBuildStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ImageBuildExecutionStrategy(StrEnum):
    HUB_MANAGED = "hub_managed"
    CUSTOMER_GITHUB_ACTIONS = "customer_github_actions"


@dataclass(frozen=True, slots=True)
class ImageBuildCapacity:
    active_builds: int
    maximum_builds: int

    def __post_init__(self) -> None:
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in (self.active_builds, self.maximum_builds)
        ):
            raise DomainError("Build capacity facts must be non-negative integers.")

    def require_available(self) -> None:
        if self.active_builds >= self.maximum_builds:
            raise ResourceQuotaExceeded("Configured image-build capacity is exhausted.")


@dataclass(frozen=True, slots=True)
class ImageBuildRetryPolicy:
    max_attempts: int = 3
    initial_delay: timedelta = timedelta(seconds=5)
    maximum_delay: timedelta = timedelta(minutes=5)

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_attempts, bool)
            or not isinstance(self.max_attempts, int)
            or self.max_attempts < 1
            or not isinstance(self.initial_delay, timedelta)
            or self.initial_delay <= timedelta(0)
            or not isinstance(self.maximum_delay, timedelta)
            or self.maximum_delay < self.initial_delay
        ):
            raise DomainError("Build retry policy is invalid.")

    def permits(self, *, attempts: int, retryable: bool) -> bool:
        if (
            isinstance(attempts, bool)
            or not isinstance(attempts, int)
            or attempts < 0
            or not isinstance(retryable, bool)
        ):
            raise DomainError("Build retry decision inputs are invalid.")
        return retryable and attempts < self.max_attempts

    def delay_after(self, *, attempts: int) -> timedelta:
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            raise DomainError("Build retry attempt number is invalid.")
        return exponential_retry_delay(
            attempts=attempts,
            initial_delay=self.initial_delay,
            maximum_delay=self.maximum_delay,
        )


@dataclass(frozen=True, slots=True)
class ImageBuild:
    id: UUID
    project_id: UUID
    repository_id: UUID
    target_id: str
    source_revision: SourceRevision
    configuration_digest: str
    architecture: str
    status: ImageBuildStatus
    generation: int
    version: int
    attempts: int
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    artifact: OciImageArtifact | None = None
    failure_code: str | None = None
    dockerfile_path: str = "Dockerfile"
    build_context: str = "."
    service_id: UUID | None = None
    service_configuration_revision: int | None = None
    service_configuration: DeploymentSpecification | None = None
    execution_strategy: ImageBuildExecutionStrategy = ImageBuildExecutionStrategy.HUB_MANAGED
    external_cancel_confirmed_at: datetime | None = None

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID) for value in (self.id, self.project_id, self.repository_id)
        ):
            raise DomainError("Build identities must be UUIDs.")
        if not isinstance(self.target_id, str) or not re.fullmatch(
            r"[a-z0-9][a-z0-9_-]{0,99}", self.target_id
        ):
            raise DomainError("Build target identity is invalid.")
        if not isinstance(self.source_revision, SourceRevision):
            raise DomainError("Build source revision is invalid.")
        service_snapshot_present = (
            self.service_id is not None
            and self.service_configuration_revision is not None
            and self.service_configuration is not None
        )
        if self.service_id is None and (
            self.service_configuration_revision is not None
            or self.service_configuration is not None
        ):
            raise DomainError("Build service configuration snapshot is incomplete.")
        if self.service_id is not None:
            if not isinstance(self.service_id, UUID) or not service_snapshot_present:
                raise DomainError("Build service configuration snapshot is incomplete.")
            if (
                isinstance(self.service_configuration_revision, bool)
                or not isinstance(self.service_configuration_revision, int)
                or self.service_configuration_revision < 1
                or not isinstance(self.service_configuration, DeploymentSpecification)
            ):
                raise DomainError("Build service configuration snapshot is invalid.")
        if not isinstance(self.configuration_digest, str) or not _CONFIGURATION_DIGEST.fullmatch(
            self.configuration_digest
        ):
            raise DomainError("Build configuration digest is invalid.")
        if (
            not isinstance(self.architecture, str)
            or self.architecture not in _SUPPORTED_ARCHITECTURES
        ):
            raise DomainError("Build architecture is unsupported.")
        _validate_repository_path(self.dockerfile_path, "Dockerfile path")
        _validate_repository_path(self.build_context, "build context", allow_dot=True)
        if self.build_context != "." and not self.dockerfile_path.startswith(
            self.build_context + "/"
        ):
            raise DomainError("Build Dockerfile must be inside its build context.")
        if not isinstance(self.status, ImageBuildStatus):
            raise DomainError("Build status is invalid.")
        if not isinstance(self.execution_strategy, ImageBuildExecutionStrategy):
            raise DomainError("Build execution strategy is invalid.")
        if self.execution_strategy is ImageBuildExecutionStrategy.HUB_MANAGED:
            if self.target_id == "github-actions":
                raise DomainError("Hub-managed builds cannot carry GitHub Actions state.")
        elif self.target_id != "github-actions":
            raise DomainError("Customer workflow builds require the GitHub Actions target.")
        if self.external_cancel_confirmed_at is not None:
            _aware(self.external_cancel_confirmed_at, "external cancellation confirmation time")
            if (
                self.status is not ImageBuildStatus.CANCELLED
                or self.execution_strategy
                is not ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                or self.completed_at is None
                or self.external_cancel_confirmed_at < self.completed_at
            ):
                raise DomainError("External cancellation confirmation is invalid.")
        if (
            isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 1
            or isinstance(self.version, bool)
            or not isinstance(self.version, int)
            or self.version < 0
            or isinstance(self.attempts, bool)
            or not isinstance(self.attempts, int)
            or self.attempts < 0
        ):
            raise DomainError("Build generation and attempt count are invalid.")
        _aware(self.created_at, "creation time")
        if self.started_at is not None:
            _aware(self.started_at, "start time")
            if self.started_at < self.created_at:
                raise DomainError("Build cannot start before it was accepted.")
        if self.completed_at is not None:
            _aware(self.completed_at, "completion time")
            if self.completed_at < self.created_at or (
                self.started_at is not None and self.completed_at < self.started_at
            ):
                raise DomainError("Build cannot complete before it starts.")
        if self.failure_code is not None and (
            not isinstance(self.failure_code, str) or not _FAILURE_CODE.fullmatch(self.failure_code)
        ):
            raise DomainError("Build failure code is invalid.")
        self._validate_lifecycle()

    @classmethod
    def accept(
        cls,
        *,
        build_id: UUID,
        project_id: UUID,
        repository_id: UUID,
        target: InfrastructureTarget,
        source_revision: SourceRevision,
        architecture: str,
        now: datetime,
        dockerfile_path: str = "Dockerfile",
        build_context: str = ".",
        service_id: UUID | None = None,
        service_configuration_revision: int | None = None,
        service_configuration: DeploymentSpecification | None = None,
    ) -> ImageBuild:
        if not isinstance(target, InfrastructureTarget):
            raise DomainError("Build infrastructure target is invalid.")
        target.require(TargetCapability.IMAGE_BUILD)
        configuration_digest = image_build_configuration_digest(
            dockerfile_path=dockerfile_path,
            build_context=build_context,
            architecture=architecture,
            service_id=service_id,
            service_configuration_revision=service_configuration_revision,
        )
        return cls(
            id=build_id,
            project_id=project_id,
            repository_id=repository_id,
            target_id=target.id,
            source_revision=source_revision,
            configuration_digest=configuration_digest,
            architecture=architecture,
            status=ImageBuildStatus.QUEUED,
            generation=1,
            version=0,
            attempts=0,
            created_at=now,
            dockerfile_path=dockerfile_path,
            build_context=build_context,
            service_id=service_id,
            service_configuration_revision=service_configuration_revision,
            service_configuration=service_configuration,
        )

    @classmethod
    def accept_customer_workflow(
        cls,
        *,
        build_id: UUID,
        project_id: UUID,
        repository_id: UUID,
        source_revision: SourceRevision,
        architecture: str,
        now: datetime,
        dockerfile_path: str,
        build_context: str,
        service_id: UUID,
        service_configuration_revision: int,
        service_configuration: DeploymentSpecification,
    ) -> ImageBuild:
        """Accept a service build that will execute through the customer-owned workflow."""
        if not isinstance(service_configuration, DeploymentSpecification):
            raise DomainError("Customer workflow builds require a service configuration snapshot.")
        configuration_digest = image_build_configuration_digest(
            dockerfile_path=dockerfile_path,
            build_context=build_context,
            architecture=architecture,
            service_id=service_id,
            service_configuration_revision=service_configuration_revision,
        )
        return cls(
            id=build_id,
            project_id=project_id,
            repository_id=repository_id,
            target_id="github-actions",
            source_revision=source_revision,
            configuration_digest=configuration_digest,
            architecture=architecture,
            status=ImageBuildStatus.QUEUED,
            generation=1,
            version=0,
            attempts=0,
            created_at=now,
            dockerfile_path=dockerfile_path,
            build_context=build_context,
            service_id=service_id,
            service_configuration_revision=service_configuration_revision,
            service_configuration=service_configuration,
            execution_strategy=ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS,
        )

    @property
    def deployable_artifact(self) -> OciImageArtifact | None:
        return self.artifact if self.status is ImageBuildStatus.SUCCEEDED else None

    def apply_worker_result(
        self,
        *,
        generation: int,
        expected_version: int,
        attempt: int,
        outcome: Literal["succeeded", "failed"],
        started_at: datetime,
        completed_at: datetime,
        artifact: OciImageArtifact | None = None,
        failure_code: str | None = None,
    ) -> ImageBuild:
        """Apply one fenced technical observation without importing its wire contract."""
        self._require_generation(generation)
        _aware(started_at, "worker execution start time")
        _aware(completed_at, "worker execution completion time")
        if completed_at < started_at:
            raise DomainError("Worker execution completion cannot predate its start.")
        if (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version != self.version
            or isinstance(attempt, bool)
            or not isinstance(attempt, int)
            or attempt < max(1, self.attempts)
            or outcome not in {"succeeded", "failed"}
            or self.status not in {ImageBuildStatus.QUEUED, ImageBuildStatus.RUNNING}
        ):
            raise TransitionViolation("Worker build result is stale or no longer applicable.")
        if outcome == "succeeded":
            if artifact is None or failure_code is not None:
                raise DomainError("Successful worker result requires an immutable artifact.")
            if not self._artifact_matches(
                artifact, completed_at=completed_at, started_at=started_at
            ):
                raise DomainError("Worker artifact does not match the accepted build inputs.")
        elif (
            artifact is not None
            or not isinstance(failure_code, str)
            or not _FAILURE_CODE.fullmatch(failure_code)
        ):
            raise DomainError("Failed worker result requires a safe failure code.")
        return replace(
            self,
            status=(
                ImageBuildStatus.SUCCEEDED if outcome == "succeeded" else ImageBuildStatus.FAILED
            ),
            version=self.version + 1,
            attempts=attempt,
            started_at=self.started_at or started_at,
            completed_at=completed_at,
            artifact=artifact,
            failure_code=failure_code,
        )

    def cancel(self, *, generation: int, now: datetime) -> ImageBuild:
        self._require_generation(generation)
        _aware(now, "cancellation time")
        if self.status not in {ImageBuildStatus.QUEUED, ImageBuildStatus.RUNNING}:
            raise TransitionViolation("Only an active build can be cancelled.")
        return replace(
            self,
            status=ImageBuildStatus.CANCELLED,
            version=self.version + 1,
            completed_at=now,
            artifact=None,
            failure_code=None,
        )

    def retry(self, *, now: datetime, max_attempts: int) -> ImageBuild:
        _aware(now, "retry time")
        if (
            self.status not in {ImageBuildStatus.FAILED, ImageBuildStatus.CANCELLED}
            or isinstance(max_attempts, bool)
            or not isinstance(max_attempts, int)
            or max_attempts < 1
            or self.attempts >= max_attempts
        ):
            raise TransitionViolation("Build is not eligible for retry.")
        if (
            self.status is ImageBuildStatus.CANCELLED
            and self.execution_strategy is ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            and self.started_at is not None
            and self.external_cancel_confirmed_at is None
        ):
            raise TransitionViolation(
                "A customer workflow build cannot be retried before cancellation is confirmed."
            )
        if self.completed_at is not None and now < self.completed_at:
            raise DomainError("Build cannot be retried before its previous attempt ends.")
        return replace(
            self,
            status=ImageBuildStatus.QUEUED,
            generation=self.generation + 1,
            version=self.version + 1,
            started_at=None,
            completed_at=None,
            artifact=None,
            failure_code=None,
            external_cancel_confirmed_at=None,
        )

    def _require_generation(self, generation: int) -> None:
        require_current_generation(actual=self.generation, expected=generation, execution="Build")

    def _validate_lifecycle(self) -> None:
        if self.status is ImageBuildStatus.QUEUED:
            if self.completed_at is not None or self.artifact is not None or self.failure_code:
                raise DomainError("A queued build cannot have a terminal outcome.")
            if self.attempts == 0:
                if self.started_at is not None:
                    raise DomainError("An unstarted build cannot have a start time.")
            elif self.started_at is not None:
                raise DomainError("A retried build must clear its previous start time.")
        elif self.status is ImageBuildStatus.RUNNING:
            if (
                self.attempts < 1
                or self.started_at is None
                or self.completed_at is not None
                or self.artifact is not None
                or self.failure_code is not None
            ):
                raise DomainError("A running build requires a valid execution start time.")
        elif self.status is ImageBuildStatus.SUCCEEDED:
            if (
                self.attempts < 1
                or self.started_at is None
                or self.completed_at is None
                or self.artifact is None
                or self.failure_code is not None
                or not self._artifact_matches(self.artifact, completed_at=self.completed_at)
            ):
                raise DomainError("A successful build requires its immutable artifact.")
        elif self.status is ImageBuildStatus.FAILED:
            if (
                self.attempts < 1
                or self.started_at is None
                or self.completed_at is None
                or self.failure_code is None
                or self.artifact is not None
            ):
                raise DomainError("A failed build requires a failure outcome and no artifact.")
        elif self.status is ImageBuildStatus.CANCELLED:
            if (
                self.completed_at is None
                or self.artifact is not None
                or self.failure_code is not None
                or (self.started_at is not None and self.attempts < 1)
                or (
                    self.external_cancel_confirmed_at is not None
                    and (
                        self.execution_strategy
                        is not ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                        or self.started_at is None
                    )
                )
            ):
                raise DomainError("A cancelled build requires a terminal time and no artifact.")

    def _artifact_matches(
        self,
        artifact: OciImageArtifact | None,
        *,
        completed_at: datetime | None,
        started_at: datetime | None = None,
    ) -> bool:
        execution_started_at = self.started_at if started_at is None else started_at
        return (
            isinstance(artifact, OciImageArtifact)
            and completed_at is not None
            and execution_started_at is not None
            and artifact.build_id == self.id
            and artifact.project_id == self.project_id
            and artifact.repository_id == self.repository_id
            and artifact.source_revision == self.source_revision
            and artifact.configuration_digest == self.configuration_digest
            and artifact.architecture == self.architecture
            and execution_started_at <= artifact.created_at <= completed_at
        )
