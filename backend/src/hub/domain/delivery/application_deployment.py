"""Hub-managed application deployment lifecycle, separate from provider deployments."""

import ipaddress
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal
from urllib.parse import unquote, urlsplit
from uuid import UUID

from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuild, ImageBuildExecutionStrategy
from hub.domain.delivery.specification import ApplicationResources, DeploymentSpecification
from hub.domain.delivery.target import ApplicationDeploymentTarget
from hub.domain.errors import DomainError, ResourceQuotaExceeded, TransitionViolation
from hub.domain.execution.policy import exponential_retry_delay, require_current_generation
from hub.domain.projects.environment import Environment, EnvironmentLifetime
from hub.domain.resources.capacity import Capacity

_FAILURE_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_PERCENT_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_ROUTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}\Z")


def _aware(value: datetime, field: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError(f"Deployment {field} must be a timezone-aware datetime.")


class ApplicationDeploymentStatus(StrEnum):
    REQUESTED = "requested"
    DEPLOYING = "deploying"
    VERIFYING = "verifying"
    READY = "ready"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DELETING = "deleting"
    DELETED = "deleted"


class ApplicationDeploymentExecutionStrategy(StrEnum):
    HUB_MANAGED = "hub_managed"
    CUSTOMER_GITHUB_ACTIONS = "customer_github_actions"


@dataclass(frozen=True, slots=True)
class ApplicationDeploymentCapacity:
    active_deployments: int
    active_cpu_millis: int
    active_memory_bytes: int
    target_capacity: Capacity

    def __post_init__(self) -> None:
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in (self.active_deployments, self.active_cpu_millis, self.active_memory_bytes)
        ):
            raise DomainError("Deployment capacity values must be non-negative integers.")
        if not isinstance(self.target_capacity, Capacity):
            raise DomainError("Deployment target capacity is invalid.")

    def require_available(self, resources: ApplicationResources) -> None:
        if not isinstance(resources, ApplicationResources):
            raise DomainError("Deployment resource request is invalid.")
        if (
            self.active_deployments >= self.target_capacity.resources
            or self.active_cpu_millis + resources.cpu_millis > self.target_capacity.cpu_millis
            or self.active_memory_bytes + resources.memory_bytes > self.target_capacity.memory_bytes
        ):
            raise ResourceQuotaExceeded("Configured deployment capacity is exhausted.")


@dataclass(frozen=True, slots=True)
class ApplicationDeploymentRetryPolicy:
    max_attempts: int = 3
    base_delay_seconds: int = 2
    maximum_delay_seconds: int = 60

    def __post_init__(self) -> None:
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 1
            for value in (
                self.max_attempts,
                self.base_delay_seconds,
                self.maximum_delay_seconds,
            )
        ):
            raise DomainError("Deployment retry policy values must be positive integers.")
        if self.base_delay_seconds > self.maximum_delay_seconds:
            raise DomainError("Deployment retry delay cannot exceed its configured maximum.")

    def permits(self, *, attempts: int, retryable: bool) -> bool:
        if (
            isinstance(attempts, bool)
            or not isinstance(attempts, int)
            or attempts < 0
            or not isinstance(retryable, bool)
        ):
            raise DomainError("Deployment retry decision inputs are invalid.")
        return retryable and attempts < self.max_attempts

    def delay_after(self, *, attempts: int) -> timedelta:
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            raise DomainError("Deployment retry attempt count is invalid.")
        return exponential_retry_delay(
            attempts=attempts,
            initial_delay=timedelta(seconds=self.base_delay_seconds),
            maximum_delay=timedelta(seconds=self.maximum_delay_seconds),
        )


@dataclass(frozen=True, slots=True)
class ApplicationEndpoint:
    url: str
    routing_reference: str

    def __post_init__(self) -> None:
        if not isinstance(self.url, str) or len(self.url) > 2048:
            raise DomainError("Deployment endpoint must be a valid HTTPS URL.")
        try:
            parsed = urlsplit(self.url)
            hostname = parsed.hostname
            port = parsed.port
        except ValueError as error:
            raise DomainError("Deployment endpoint must be a valid HTTPS URL.") from error
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or "?" in self.url
            or "#" in self.url
            or parsed.netloc.endswith(":")
            or "\\" in self.url
            or any(
                character.isspace() or ord(character) < 32 or ord(character) == 127
                for character in self.url
            )
            or _PERCENT_ESCAPE.search(parsed.path) is not None
            or any(
                ord(character) < 32 or ord(character) == 127 or character == "\\"
                for character in unquote(parsed.path)
            )
        ):
            raise DomainError("Deployment endpoint must be a valid HTTPS URL.")
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            labels = hostname.rstrip(".").split(".")
            numeric_address_candidate = all(character in "0123456789." for character in hostname)
            if (
                numeric_address_candidate
                or len(hostname) > 253
                or hostname.endswith(".")
                or not labels
                or any(not _DNS_LABEL.fullmatch(label) for label in labels)
            ):
                raise DomainError("Deployment endpoint host is invalid.") from None
        if port is not None and not 1 <= port <= 65535:
            raise DomainError("Deployment endpoint port is invalid.")
        if not isinstance(self.routing_reference, str) or not _ROUTE.fullmatch(
            self.routing_reference
        ):
            raise DomainError("Deployment routing reference is invalid.")


@dataclass(frozen=True, slots=True)
class ApplicationDeployment:
    id: UUID
    project_id: UUID
    environment_id: UUID | None
    repository_id: UUID
    build_id: UUID
    artifact: OciImageArtifact
    target_id: str | None
    specification: DeploymentSpecification
    status: ApplicationDeploymentStatus
    generation: int
    version: int
    attempts: int
    created_at: datetime
    started_at: datetime | None = None
    endpoint_observed_at: datetime | None = None
    ready_at: datetime | None = None
    completed_at: datetime | None = None
    deletion_requested_at: datetime | None = None
    deleted_at: datetime | None = None
    endpoint: ApplicationEndpoint | None = None
    failure_code: str | None = None
    project_environment_id: UUID | None = None
    execution_strategy: ApplicationDeploymentExecutionStrategy = (
        ApplicationDeploymentExecutionStrategy.HUB_MANAGED
    )

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (
                self.id,
                self.project_id,
                self.repository_id,
                self.build_id,
            )
        ):
            raise DomainError("Deployment identities must be UUIDs.")
        if (self.environment_id is None) == (self.project_environment_id is None) or any(
            value is not None and not isinstance(value, UUID)
            for value in (self.environment_id, self.project_environment_id)
        ):
            raise DomainError("Deployment must belong to one project or temporary environment.")
        if not isinstance(self.execution_strategy, ApplicationDeploymentExecutionStrategy):
            raise DomainError("Deployment execution strategy is invalid.")
        if self.execution_strategy is ApplicationDeploymentExecutionStrategy.HUB_MANAGED:
            if self.project_environment_id is not None:
                raise DomainError("Hub-managed deployments cannot carry customer workflow state.")
        elif self.project_environment_id is None:
            raise DomainError("Customer workflow deployments require a persistent environment.")
        if not isinstance(self.specification, DeploymentSpecification):
            raise DomainError("Deployment specification is invalid.")
        if (
            not isinstance(self.artifact, OciImageArtifact)
            or self.artifact.build_id != self.build_id
            or self.artifact.project_id != self.project_id
            or self.artifact.repository_id != self.repository_id
        ):
            raise DomainError(
                "Deployment artifact must belong to its project and repository build."
            )
        if (
            self.execution_strategy
            is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
        ):
            if self.target_id is not None:
                raise DomainError("Customer deployments cannot require an operator target.")
        elif (
            not isinstance(self.target_id, str)
            or not self.target_id
            or (
                self.specification.target_id is not None
                and self.target_id != self.specification.target_id
            )
        ):
            raise DomainError("Deployment target must match its validated specification.")
        if not isinstance(self.status, ApplicationDeploymentStatus):
            raise DomainError("Deployment status is invalid.")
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
            raise DomainError("Deployment generation, version, or attempt count is invalid.")
        _aware(self.created_at, "creation time")
        for field, timestamp in (
            ("start time", self.started_at),
            ("endpoint observation time", self.endpoint_observed_at),
            ("ready time", self.ready_at),
            ("completion time", self.completed_at),
            ("deletion request time", self.deletion_requested_at),
            ("deletion time", self.deleted_at),
        ):
            if timestamp is not None:
                _aware(timestamp, field)
                if timestamp < self.created_at:
                    raise DomainError(f"Deployment {field} cannot precede creation.")
        if self.started_at is not None and self.attempts < 1:
            raise DomainError("A deployment provider execution requires an attempt.")
        if self.failure_code is not None and (
            not isinstance(self.failure_code, str) or not _FAILURE_CODE.fullmatch(self.failure_code)
        ):
            raise DomainError("Deployment failure code is invalid.")
        if self.endpoint_observed_at is not None and (
            self.started_at is None or self.endpoint_observed_at < self.started_at
        ):
            raise DomainError("Deployment endpoint cannot be observed before provider execution.")
        if self.ready_at is not None and (
            self.endpoint_observed_at is None or self.ready_at < self.endpoint_observed_at
        ):
            raise DomainError("Deployment cannot become healthy before endpoint discovery.")
        self._validate_lifecycle()

    @classmethod
    def request(
        cls,
        *,
        deployment_id: UUID,
        environment_id: UUID,
        environment_project_id: UUID,
        build: ImageBuild,
        target: ApplicationDeploymentTarget,
        specification: DeploymentSpecification,
        now: datetime,
    ) -> ApplicationDeployment:
        if not isinstance(build, ImageBuild) or build.deployable_artifact is None:
            raise DomainError("Deployment requires a successful build artifact.")
        if environment_project_id != build.project_id:
            raise DomainError("Deployment environment must belong to the build project.")
        if not isinstance(target, ApplicationDeploymentTarget):
            raise DomainError("Deployment infrastructure target is invalid.")
        if not isinstance(specification, DeploymentSpecification):
            raise DomainError("Deployment specification is invalid.")
        if specification.target_id is not None and specification.target_id != target.id:
            raise DomainError("Deployment specification must select the approved target.")
        _aware(now, "creation time")
        return cls(
            id=deployment_id,
            project_id=build.project_id,
            environment_id=environment_id,
            repository_id=build.repository_id,
            build_id=build.id,
            artifact=build.deployable_artifact,
            target_id=target.id,
            specification=specification,
            status=ApplicationDeploymentStatus.REQUESTED,
            generation=1,
            version=0,
            attempts=0,
            created_at=now,
        )

    @classmethod
    def request_customer_workflow(
        cls,
        *,
        deployment_id: UUID,
        environment: Environment,
        build: ImageBuild,
        now: datetime,
    ) -> ApplicationDeployment:
        """Request a persistent release using the immutable successful service build."""
        if (
            not isinstance(environment, Environment)
            or environment.lifetime is not EnvironmentLifetime.PERSISTENT
            or environment.customer_server_id is None
            or environment.domain is None
        ):
            raise DomainError("Customer workflow deployment requires an assigned persistent env.")
        if (
            not isinstance(build, ImageBuild)
            or build.execution_strategy is not ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            or build.deployable_artifact is None
            or build.service_id is None
            or build.service_configuration is None
            or build.project_id != environment.project_id
            or build.service_configuration.preview_enabled
        ):
            raise DomainError("Persistent deployment requires a successful customer service build.")
        _aware(now, "creation time")
        return cls(
            id=deployment_id,
            project_id=build.project_id,
            environment_id=None,
            project_environment_id=environment.id,
            repository_id=build.repository_id,
            build_id=build.id,
            artifact=build.deployable_artifact,
            target_id=None,
            specification=build.service_configuration,
            status=ApplicationDeploymentStatus.REQUESTED,
            generation=1,
            version=0,
            attempts=0,
            created_at=now,
            execution_strategy=ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS,
        )

    def start_external(self, *, generation: int, now: datetime) -> ApplicationDeployment:
        self._require_generation(generation)
        _aware(now, "external workflow start time")
        if (
            self.execution_strategy
            is not ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            or self.status is not ApplicationDeploymentStatus.REQUESTED
        ):
            raise TransitionViolation(
                "Only a requested customer workflow deployment can start externally."
            )
        return replace(
            self,
            status=ApplicationDeploymentStatus.DEPLOYING,
            version=self.version + 1,
            attempts=self.attempts + 1,
            started_at=now,
            failure_code=None,
        )

    def continue_external_observation(self, *, now: datetime) -> ApplicationDeployment:
        self._require_customer_workflow()
        _aware(now, "provider observation time")
        if (
            self.status
            not in {ApplicationDeploymentStatus.DEPLOYING, ApplicationDeploymentStatus.VERIFYING}
            or self.started_at is None
            or now < self.started_at
        ):
            raise TransitionViolation("Deployment is not awaiting an external observation.")
        return replace(
            self,
            version=self.version + 1,
        )

    def record_external_endpoint(
        self,
        *,
        endpoint: ApplicationEndpoint,
        now: datetime,
    ) -> ApplicationDeployment:
        self._require_customer_workflow()
        _aware(now, "endpoint observation time")
        if (
            self.status is not ApplicationDeploymentStatus.DEPLOYING
            or self.started_at is None
            or now < self.started_at
            or not isinstance(endpoint, ApplicationEndpoint)
        ):
            raise TransitionViolation("External deployment endpoint observation is invalid.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.VERIFYING,
            version=self.version + 1,
            endpoint=endpoint,
            endpoint_observed_at=now,
        )

    def verify_external_health(self, *, healthy: bool, now: datetime) -> ApplicationDeployment:
        self._require_customer_workflow()
        _aware(now, "external health observation time")
        if (
            self.status is not ApplicationDeploymentStatus.VERIFYING
            or self.started_at is None
            or self.endpoint_observed_at is None
            or now < self.endpoint_observed_at
            or not isinstance(healthy, bool)
        ):
            raise TransitionViolation("External deployment health observation is invalid.")
        if not healthy:
            return replace(
                self,
                status=ApplicationDeploymentStatus.FAILED,
                version=self.version + 1,
                completed_at=now,
                endpoint=None,
                endpoint_observed_at=None,
                ready_at=None,
                failure_code="health_check_failed",
            )
        return replace(
            self,
            status=ApplicationDeploymentStatus.READY,
            version=self.version + 1,
            ready_at=now,
            failure_code=None,
        )

    def fail_external(self, *, failure_code: str, now: datetime) -> ApplicationDeployment:
        self._require_customer_workflow()
        _aware(now, "external failure time")
        if (
            self.status
            not in {ApplicationDeploymentStatus.DEPLOYING, ApplicationDeploymentStatus.VERIFYING}
            or self.started_at is None
            or now < max(value for value in (self.started_at, self.endpoint_observed_at) if value)
            or not isinstance(failure_code, str)
            or not _FAILURE_CODE.fullmatch(failure_code)
        ):
            raise TransitionViolation("External deployment cannot accept this failure result.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.FAILED,
            version=self.version + 1,
            completed_at=now,
            endpoint=None,
            endpoint_observed_at=None,
            ready_at=None,
            failure_code=failure_code,
        )

    def _require_customer_workflow(self) -> None:
        if (
            self.execution_strategy
            is not ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            or self.project_environment_id is None
        ):
            raise TransitionViolation("Deployment is not owned by a customer workflow.")

    @property
    def public_endpoint(self) -> ApplicationEndpoint | None:
        return self.endpoint if self.status is ApplicationDeploymentStatus.READY else None

    def apply_execution_observation(
        self,
        *,
        generation: int,
        expected_version: int,
        operation: Literal["deploying", "verifying", "deleting"],
        outcome: Literal["succeeded", "failed"],
        attempt: int,
        started_at: datetime,
        completed_at: datetime,
        endpoint: ApplicationEndpoint | None = None,
        healthy: bool | None = None,
        provider_absent: bool | None = None,
        failure_code: str | None = None,
    ) -> ApplicationDeployment:
        """Apply one fenced observation from the independent Worker runtime."""
        self._require_generation(generation)
        if (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version != self.version
            or isinstance(attempt, bool)
            or not isinstance(attempt, int)
            or attempt < 1
        ):
            raise TransitionViolation("Deployment execution observation is stale or invalid.")
        _aware(started_at, "execution start time")
        _aware(completed_at, "execution completion time")
        if completed_at < started_at:
            raise DomainError("Deployment execution completion cannot predate its start.")
        if operation == "deploying":
            if self.status not in {
                ApplicationDeploymentStatus.REQUESTED,
                ApplicationDeploymentStatus.DEPLOYING,
            }:
                raise TransitionViolation("Deployment is not awaiting provider creation.")
            if self.status is ApplicationDeploymentStatus.DEPLOYING and self.started_at is not None:
                started_at = self.started_at
            if outcome == "succeeded":
                if not isinstance(endpoint, ApplicationEndpoint):
                    raise DomainError("A successful deployment requires a valid endpoint.")
                return replace(
                    self,
                    status=ApplicationDeploymentStatus.VERIFYING,
                    version=self.version + 1,
                    attempts=max(self.attempts, attempt),
                    started_at=started_at,
                    endpoint=endpoint,
                    endpoint_observed_at=completed_at,
                    failure_code=None,
                )
            return self._execution_failed(
                failure_code=failure_code,
                attempt=attempt,
                started_at=started_at,
                completed_at=completed_at,
            )

        if operation == "verifying":
            if self.status is not ApplicationDeploymentStatus.VERIFYING:
                raise TransitionViolation("Deployment is not awaiting a health observation.")
            if outcome == "failed":
                return self._execution_failed(
                    failure_code=failure_code,
                    attempt=attempt,
                    started_at=self.started_at or started_at,
                    completed_at=completed_at,
                )
            if not isinstance(healthy, bool):
                raise DomainError("Deployment health observation must be boolean.")
            if healthy:
                return replace(
                    self,
                    status=ApplicationDeploymentStatus.READY,
                    version=self.version + 1,
                    attempts=max(self.attempts, attempt),
                    ready_at=completed_at,
                    failure_code=None,
                )
            health_deadline = (self.started_at or started_at) + timedelta(
                seconds=self.specification.health_check.timeout_seconds
            )
            if completed_at >= health_deadline:
                return self._execution_failed(
                    failure_code="health_check_failed",
                    attempt=attempt,
                    started_at=self.started_at or started_at,
                    completed_at=completed_at,
                )
            return replace(
                self,
                version=self.version + 1,
                attempts=max(self.attempts, attempt),
            )

        if self.status is not ApplicationDeploymentStatus.DELETING:
            raise TransitionViolation("Deployment is not awaiting provider cleanup.")
        if outcome == "failed":
            if not isinstance(failure_code, str) or not _FAILURE_CODE.fullmatch(failure_code):
                raise DomainError("Deployment failure code is invalid.")
            return replace(
                self,
                version=self.version + 1,
                attempts=max(self.attempts, attempt),
            )
        if not isinstance(provider_absent, bool):
            raise DomainError("Deployment cleanup observation must be boolean.")
        if not provider_absent:
            return replace(
                self,
                version=self.version + 1,
                attempts=max(self.attempts, attempt),
            )
        return replace(
            self,
            status=ApplicationDeploymentStatus.DELETED,
            version=self.version + 1,
            attempts=max(self.attempts, attempt),
            deleted_at=completed_at,
            failure_code=None,
        )

    def _execution_failed(
        self,
        *,
        failure_code: str | None,
        attempt: int,
        started_at: datetime,
        completed_at: datetime,
    ) -> ApplicationDeployment:
        if not isinstance(failure_code, str) or not _FAILURE_CODE.fullmatch(failure_code):
            raise DomainError("Deployment failure code is invalid.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.FAILED,
            version=self.version + 1,
            attempts=max(self.attempts, attempt),
            started_at=started_at,
            completed_at=completed_at,
            endpoint=None,
            endpoint_observed_at=None,
            ready_at=None,
            failure_code=failure_code,
        )

    def cancel(self, *, generation: int, now: datetime) -> ApplicationDeployment:
        self._require_generation(generation)
        _aware(now, "cancellation time")
        if self.status not in {
            ApplicationDeploymentStatus.REQUESTED,
            ApplicationDeploymentStatus.DEPLOYING,
            ApplicationDeploymentStatus.VERIFYING,
        }:
            raise TransitionViolation("Only an active deployment can be cancelled.")
        latest_event = (
            max(
                value for value in (self.started_at, self.endpoint_observed_at) if value is not None
            )
            if self.started_at is not None
            else self.created_at
        )
        if now < latest_event:
            raise DomainError(
                "Deployment cannot be cancelled before its latest provider observation."
            )
        return replace(
            self,
            status=ApplicationDeploymentStatus.CANCELLED,
            generation=self.generation + 1,
            version=self.version + 1,
            completed_at=now,
            endpoint=None,
            endpoint_observed_at=None,
            ready_at=None,
            failure_code=None,
        )

    def retry(self, *, now: datetime, max_attempts: int) -> ApplicationDeployment:
        _aware(now, "retry time")
        if (
            self.status
            not in {ApplicationDeploymentStatus.FAILED, ApplicationDeploymentStatus.CANCELLED}
            or isinstance(max_attempts, bool)
            or not isinstance(max_attempts, int)
            or max_attempts < 1
            or self.attempts >= max_attempts
        ):
            raise TransitionViolation("Deployment is not eligible for retry.")
        if self.completed_at is not None and now < self.completed_at:
            raise DomainError("Deployment cannot be retried before its previous attempt ends.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.REQUESTED,
            generation=self.generation + 1,
            version=self.version + 1,
            started_at=None,
            endpoint_observed_at=None,
            ready_at=None,
            completed_at=None,
            endpoint=None,
            failure_code=None,
            deletion_requested_at=None,
        )

    def request_deletion(self, *, now: datetime) -> ApplicationDeployment:
        _aware(now, "deletion request time")
        if self.project_environment_id is not None:
            raise TransitionViolation(
                "Persistent environment releases require an explicit destructive operation."
            )
        if self.status is ApplicationDeploymentStatus.DELETED:
            return self
        if self.status is ApplicationDeploymentStatus.DELETING:
            return self
        latest_event = max(
            value
            for value in (
                self.created_at,
                self.started_at,
                self.endpoint_observed_at,
                self.ready_at,
                self.completed_at,
            )
            if value is not None
        )
        if now < latest_event:
            raise DomainError("Deployment cleanup cannot be requested before its latest state.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.DELETING,
            generation=self.generation + 1,
            version=self.version + 1,
            endpoint=None,
            endpoint_observed_at=None,
            ready_at=None,
            deletion_requested_at=now,
            deleted_at=None,
            completed_at=None,
            failure_code=None,
        )

    def _require_generation(self, generation: int) -> None:
        require_current_generation(
            actual=self.generation, expected=generation, execution="Deployment"
        )

    def _require_status(self, generation: int, status: ApplicationDeploymentStatus) -> None:
        self._require_generation(generation)
        if self.status is not status:
            raise TransitionViolation("Deployment is not in the required lifecycle state.")

    def _validate_lifecycle(self) -> None:
        if self.status is ApplicationDeploymentStatus.REQUESTED:
            if any(
                value is not None
                for value in (
                    self.started_at,
                    self.endpoint_observed_at,
                    self.ready_at,
                    self.completed_at,
                    self.deletion_requested_at,
                    self.deleted_at,
                    self.endpoint,
                    self.failure_code,
                )
            ):
                raise DomainError("A requested deployment cannot have provider state.")
        elif self.status is ApplicationDeploymentStatus.DEPLOYING:
            if (
                self.attempts < 1
                or self.started_at is None
                or any(
                    value is not None
                    for value in (
                        self.ready_at,
                        self.completed_at,
                        self.endpoint,
                        self.endpoint_observed_at,
                        self.failure_code,
                    )
                )
            ):
                raise DomainError("A deploying application requires an active provider operation.")
        elif self.status is ApplicationDeploymentStatus.VERIFYING:
            if (
                self.attempts < 1
                or self.started_at is None
                or self.endpoint is None
                or self.endpoint_observed_at is None
                or any(
                    value is not None
                    for value in (self.ready_at, self.completed_at, self.failure_code)
                )
            ):
                raise DomainError("A deployment requires an endpoint before health verification.")
        elif self.status is ApplicationDeploymentStatus.READY:
            if (
                self.started_at is None
                or self.endpoint is None
                or self.endpoint_observed_at is None
                or self.ready_at is None
                or self.ready_at < self.endpoint_observed_at
                or self.completed_at is not None
                or self.failure_code is not None
            ):
                raise DomainError("A deployment cannot be ready before provider health succeeds.")
        elif self.status is ApplicationDeploymentStatus.FAILED:
            if (
                self.completed_at is None
                or (self.started_at is not None and self.completed_at < self.started_at)
                or (
                    self.endpoint_observed_at is not None
                    and self.completed_at < self.endpoint_observed_at
                )
                or self.endpoint is not None
                or self.endpoint_observed_at is not None
                or self.ready_at is not None
                or self.failure_code is None
            ):
                raise DomainError("A failed deployment requires a failure and no public endpoint.")
        elif self.status is ApplicationDeploymentStatus.CANCELLED:
            if (
                self.completed_at is None
                or (self.started_at is not None and self.completed_at < self.started_at)
                or (
                    self.endpoint_observed_at is not None
                    and self.completed_at < self.endpoint_observed_at
                )
                or self.endpoint is not None
                or self.endpoint_observed_at is not None
                or self.ready_at is not None
                or self.failure_code is not None
            ):
                raise DomainError("A cancelled deployment requires a terminal time.")
        elif self.status is ApplicationDeploymentStatus.DELETING:
            if (
                self.deletion_requested_at is None
                or self.deletion_requested_at < self.created_at
                or (self.started_at is not None and self.deletion_requested_at < self.started_at)
                or (
                    self.endpoint_observed_at is not None
                    and self.deletion_requested_at < self.endpoint_observed_at
                )
                or (self.ready_at is not None and self.deletion_requested_at < self.ready_at)
                or (
                    self.completed_at is not None and self.deletion_requested_at < self.completed_at
                )
                or self.endpoint is not None
                or self.endpoint_observed_at is not None
                or self.deleted_at is not None
                or self.ready_at is not None
                or self.completed_at is not None
                or self.failure_code is not None
            ):
                raise DomainError("A deleting deployment must be withdrawn and awaiting cleanup.")
        elif self.status is ApplicationDeploymentStatus.DELETED:
            if (
                self.deleted_at is None
                or self.deletion_requested_at is None
                or self.deleted_at < self.deletion_requested_at
                or self.endpoint is not None
                or self.endpoint_observed_at is not None
                or self.ready_at is not None
                or self.completed_at is not None
                or self.failure_code is not None
            ):
                raise DomainError("A deleted deployment must have confirmed provider cleanup.")
