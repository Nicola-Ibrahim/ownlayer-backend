"""Hub-managed application deployment lifecycle, separate from provider deployments."""

import ipaddress
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from urllib.parse import unquote, urlsplit
from uuid import UUID

from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuild, ImageBuildExecutionStrategy
from hub.domain.delivery.specification import ApplicationResources, DeploymentSpecification
from hub.domain.errors import DomainError, ResourceQuotaExceeded, TransitionViolation
from hub.domain.execution.policy import exponential_retry_delay, require_current_generation
from hub.domain.projects.environment import Environment, EnvironmentLifetime
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import InfrastructureTarget, TargetCapability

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
    provider_reference: str | None = None
    endpoint: ApplicationEndpoint | None = None
    failure_code: str | None = None
    claim_token: UUID | None = None
    claim_expires_at: datetime | None = None
    project_environment_id: UUID | None = None
    execution_strategy: ApplicationDeploymentExecutionStrategy = (
        ApplicationDeploymentExecutionStrategy.HUB_MANAGED
    )
    external_workflow_run_id: str | None = None
    next_observation_at: datetime | None = None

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
            if self.project_environment_id is not None or self.external_workflow_run_id is not None:
                raise DomainError("Hub-managed deployments cannot carry customer workflow state.")
        elif self.project_environment_id is None:
            raise DomainError("Customer workflow deployments require a persistent environment.")
        if self.external_workflow_run_id is not None and (
            not isinstance(self.external_workflow_run_id, str)
            or not re.fullmatch(r"[0-9]{1,20}", self.external_workflow_run_id)
        ):
            raise DomainError("External deployment workflow identity is invalid.")
        if self.next_observation_at is not None:
            _aware(self.next_observation_at, "next provider observation time")
            if self.started_at is None or self.next_observation_at < self.started_at:
                raise DomainError("Deployment observation cannot precede provider execution.")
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
        if self.provider_reference is not None and (
            not isinstance(self.provider_reference, str)
            or not self.provider_reference.strip()
            or self.provider_reference != self.provider_reference.strip()
            or len(self.provider_reference) > 255
        ):
            raise DomainError("Deployment provider reference is invalid.")
        if (self.claim_token is None) != (self.claim_expires_at is None):
            raise DomainError("Deployment claim token and expiration must be recorded together.")
        if self.claim_token is not None and (
            not isinstance(self.claim_token, UUID)
            or self.status
            not in {
                ApplicationDeploymentStatus.DEPLOYING,
                ApplicationDeploymentStatus.VERIFYING,
                ApplicationDeploymentStatus.DELETING,
            }
        ):
            raise DomainError("Deployment worker claim is invalid for its lifecycle state.")
        if self.claim_expires_at is not None:
            _aware(self.claim_expires_at, "claim expiration")
            if self.claim_expires_at <= self.created_at:
                raise DomainError("Deployment claim must expire after deployment creation.")
        if (self.started_at is None) != (self.provider_reference is None):
            raise DomainError("Deployment provider execution reference and start time must match.")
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
        target: InfrastructureTarget,
        specification: DeploymentSpecification,
        now: datetime,
    ) -> "ApplicationDeployment":
        if not isinstance(build, ImageBuild) or build.deployable_artifact is None:
            raise DomainError("Deployment requires a successful build artifact.")
        if environment_project_id != build.project_id:
            raise DomainError("Deployment environment must belong to the build project.")
        if not isinstance(target, InfrastructureTarget):
            raise DomainError("Deployment infrastructure target is invalid.")
        if not isinstance(specification, DeploymentSpecification):
            raise DomainError("Deployment specification is invalid.")
        if specification.target_id is not None and specification.target_id != target.id:
            raise DomainError("Deployment specification must select the approved target.")
        target.require(TargetCapability.CONTAINER_DEPLOYMENT)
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
    ) -> "ApplicationDeployment":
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

    def start_external(self, *, generation: int, now: datetime) -> "ApplicationDeployment":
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
            provider_reference=f"github-actions:{self.id}:{generation}",
            claim_token=None,
            claim_expires_at=None,
            external_workflow_run_id=None,
            next_observation_at=now,
            failure_code=None,
        )

    def record_external_workflow_run(self, *, run_id: str) -> "ApplicationDeployment":
        self._require_customer_workflow()
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9]{1,20}", run_id):
            raise DomainError("External deployment workflow identity is invalid.")
        if self.external_workflow_run_id is not None:
            if self.external_workflow_run_id == run_id:
                return self
            raise TransitionViolation(
                "An external workflow run is already recorded for this deployment."
            )
        return replace(self, version=self.version + 1, external_workflow_run_id=run_id)

    def continue_external_observation(
        self, *, next_observation_at: datetime
    ) -> "ApplicationDeployment":
        self._require_customer_workflow()
        _aware(next_observation_at, "next provider observation time")
        if (
            self.status
            not in {ApplicationDeploymentStatus.DEPLOYING, ApplicationDeploymentStatus.VERIFYING}
            or self.started_at is None
            or next_observation_at < self.started_at
        ):
            raise TransitionViolation("Deployment is not awaiting an external observation.")
        return replace(
            self,
            version=self.version + 1,
            next_observation_at=next_observation_at,
        )

    def record_external_endpoint(
        self,
        *,
        endpoint: ApplicationEndpoint,
        now: datetime,
        next_observation_at: datetime,
    ) -> "ApplicationDeployment":
        self._require_customer_workflow()
        _aware(now, "endpoint observation time")
        _aware(next_observation_at, "next provider observation time")
        if (
            self.status is not ApplicationDeploymentStatus.DEPLOYING
            or self.external_workflow_run_id is None
            or self.started_at is None
            or now < self.started_at
            or next_observation_at < now
            or not isinstance(endpoint, ApplicationEndpoint)
        ):
            raise TransitionViolation("External deployment endpoint observation is invalid.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.VERIFYING,
            version=self.version + 1,
            endpoint=endpoint,
            endpoint_observed_at=now,
            next_observation_at=next_observation_at,
        )

    def verify_external_health(self, *, healthy: bool, now: datetime) -> "ApplicationDeployment":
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
                next_observation_at=None,
                failure_code="health_check_failed",
            )
        return replace(
            self,
            status=ApplicationDeploymentStatus.READY,
            version=self.version + 1,
            ready_at=now,
            next_observation_at=None,
            failure_code=None,
        )

    def fail_external(self, *, failure_code: str, now: datetime) -> "ApplicationDeployment":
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
            next_observation_at=None,
            failure_code=failure_code,
            claim_token=None,
            claim_expires_at=None,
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

    def start(
        self,
        *,
        generation: int,
        provider_reference: str,
        claim_token: UUID,
        claim_expires_at: datetime,
        now: datetime,
    ) -> "ApplicationDeployment":
        self._require_generation(generation)
        _aware(now, "start time")
        self._validate_claim_input(claim_token, claim_expires_at, now)
        if (
            self.status is not ApplicationDeploymentStatus.REQUESTED
            or self.execution_strategy is not ApplicationDeploymentExecutionStrategy.HUB_MANAGED
            or not isinstance(provider_reference, str)
            or not provider_reference.strip()
            or provider_reference != provider_reference.strip()
            or len(provider_reference) > 255
        ):
            raise TransitionViolation(
                "Only a requested deployment can start with a provider reference."
            )
        if now < self.created_at:
            raise DomainError("Deployment cannot start before it was requested.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.DEPLOYING,
            version=self.version + 1,
            attempts=self.attempts + 1,
            started_at=now,
            endpoint_observed_at=None,
            provider_reference=provider_reference,
            endpoint=None,
            ready_at=None,
            completed_at=None,
            failure_code=None,
            claim_token=claim_token,
            claim_expires_at=claim_expires_at,
        )

    def record_endpoint(
        self,
        *,
        generation: int,
        claim_token: UUID,
        endpoint: ApplicationEndpoint,
        now: datetime,
    ) -> "ApplicationDeployment":
        self._require_claim(generation, claim_token, now, ApplicationDeploymentStatus.DEPLOYING)
        _aware(now, "endpoint observation time")
        if (
            self.started_at is None
            or now < self.started_at
            or not isinstance(endpoint, ApplicationEndpoint)
        ):
            raise DomainError("Deployment endpoint observation is invalid.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.VERIFYING,
            version=self.version + 1,
            endpoint=endpoint,
            endpoint_observed_at=now,
        )

    def verify_health(
        self, *, generation: int, claim_token: UUID, healthy: bool, now: datetime
    ) -> "ApplicationDeployment":
        self._require_claim(generation, claim_token, now, ApplicationDeploymentStatus.VERIFYING)
        _aware(now, "health observation time")
        if not isinstance(healthy, bool):
            raise DomainError("Deployment health observation must be confirmed.")
        if (
            self.started_at is None
            or self.endpoint_observed_at is None
            or now < self.endpoint_observed_at
        ):
            raise DomainError("Deployment health observation predates endpoint discovery.")
        if not healthy:
            return self.fail(
                generation=generation,
                claim_token=claim_token,
                failure_code="health_check_failed",
                now=now,
            )
        return replace(
            self,
            status=ApplicationDeploymentStatus.READY,
            version=self.version + 1,
            ready_at=now,
            failure_code=None,
            claim_token=None,
            claim_expires_at=None,
        )

    def fail(
        self,
        *,
        generation: int,
        claim_token: UUID,
        failure_code: str,
        now: datetime,
    ) -> "ApplicationDeployment":
        self._require_generation(generation)
        self._require_claim(generation, claim_token, now, self.status)
        _aware(now, "failure time")
        if self.status not in {
            ApplicationDeploymentStatus.REQUESTED,
            ApplicationDeploymentStatus.DEPLOYING,
            ApplicationDeploymentStatus.VERIFYING,
        }:
            raise TransitionViolation("Deployment is not active and cannot fail.")
        if not isinstance(failure_code, str) or not _FAILURE_CODE.fullmatch(failure_code):
            raise DomainError("Deployment failure code is invalid.")
        latest_event = (
            max(
                value for value in (self.started_at, self.endpoint_observed_at) if value is not None
            )
            if self.started_at is not None
            else self.created_at
        )
        if now < latest_event:
            raise DomainError("Deployment cannot fail before its latest provider observation.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.FAILED,
            version=self.version + 1,
            completed_at=now,
            endpoint=None,
            endpoint_observed_at=None,
            ready_at=None,
            failure_code=failure_code,
            claim_token=None,
            claim_expires_at=None,
        )

    def cancel(self, *, generation: int, now: datetime) -> "ApplicationDeployment":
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
            next_observation_at=None,
            failure_code=None,
            claim_token=None,
            claim_expires_at=None,
        )

    def retry(self, *, now: datetime, max_attempts: int) -> "ApplicationDeployment":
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
            provider_reference=None,
            external_workflow_run_id=None,
            next_observation_at=None,
            endpoint=None,
            failure_code=None,
            deletion_requested_at=None,
            claim_token=None,
            claim_expires_at=None,
        )

    def request_deletion(self, *, now: datetime) -> "ApplicationDeployment":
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
            claim_token=None,
            claim_expires_at=None,
        )

    def confirm_deleted(
        self, *, generation: int, claim_token: UUID, provider_absent: bool, now: datetime
    ) -> "ApplicationDeployment":
        self._require_claim(generation, claim_token, now, ApplicationDeploymentStatus.DELETING)
        _aware(now, "deletion confirmation time")
        if not isinstance(provider_absent, bool):
            raise DomainError("Deployment deletion observation must be confirmed.")
        if not provider_absent:
            return self
        if self.deletion_requested_at is None or now < self.deletion_requested_at:
            raise DomainError("Deployment deletion observation is invalid.")
        return replace(
            self,
            status=ApplicationDeploymentStatus.DELETED,
            version=self.version + 1,
            deleted_at=now,
            failure_code=None,
            claim_token=None,
            claim_expires_at=None,
        )

    def claim_cleanup(
        self, *, generation: int, claim_token: UUID, claim_expires_at: datetime, now: datetime
    ) -> "ApplicationDeployment":
        self._require_generation(generation)
        if self.execution_strategy is not ApplicationDeploymentExecutionStrategy.HUB_MANAGED:
            raise TransitionViolation(
                "Customer workflow deployments do not use worker cleanup claims."
            )
        _aware(now, "cleanup claim time")
        self._validate_claim_input(claim_token, claim_expires_at, now)
        if self.status is not ApplicationDeploymentStatus.DELETING or (
            self.claim_expires_at is not None and self.claim_expires_at > now
        ):
            raise TransitionViolation("Deployment cleanup is not claimable.")
        return replace(
            self,
            version=self.version + 1,
            claim_token=claim_token,
            claim_expires_at=claim_expires_at,
        )

    def reclaim(
        self, *, generation: int, claim_token: UUID, claim_expires_at: datetime, now: datetime
    ) -> "ApplicationDeployment":
        self._require_generation(generation)
        if self.execution_strategy is not ApplicationDeploymentExecutionStrategy.HUB_MANAGED:
            raise TransitionViolation(
                "Customer workflow deployments do not use long-lived worker claims."
            )
        _aware(now, "claim recovery time")
        self._validate_claim_input(claim_token, claim_expires_at, now)
        if (
            self.status
            not in {ApplicationDeploymentStatus.DEPLOYING, ApplicationDeploymentStatus.VERIFYING}
            or (self.claim_expires_at is not None and self.claim_expires_at > now)
            or (
                self.status is ApplicationDeploymentStatus.DEPLOYING
                and self.claim_expires_at is None
            )
        ):
            raise TransitionViolation("Deployment has no expired worker claim to recover.")
        return replace(
            self,
            version=self.version + 1,
            claim_token=claim_token,
            claim_expires_at=claim_expires_at,
        )

    def renew_claim(
        self, *, generation: int, claim_token: UUID, claim_expires_at: datetime, now: datetime
    ) -> "ApplicationDeployment":
        self._require_claim(generation, claim_token, now, self.status)
        self._validate_claim_input(claim_token, claim_expires_at, now)
        assert self.claim_expires_at is not None
        if claim_expires_at <= self.claim_expires_at:
            raise TransitionViolation("Deployment worker claim must be extended.")
        return replace(self, version=self.version + 1, claim_expires_at=claim_expires_at)

    def release_claim(
        self, *, generation: int, claim_token: UUID, now: datetime
    ) -> "ApplicationDeployment":
        self._require_claim(generation, claim_token, now, self.status)
        if self.status not in {
            ApplicationDeploymentStatus.VERIFYING,
            ApplicationDeploymentStatus.DELETING,
        }:
            raise TransitionViolation("Only a health check or cleanup claim can be released.")
        return replace(self, version=self.version + 1, claim_token=None, claim_expires_at=None)

    def _require_generation(self, generation: int) -> None:
        require_current_generation(
            actual=self.generation, expected=generation, execution="Deployment"
        )

    def _require_status(self, generation: int, status: ApplicationDeploymentStatus) -> None:
        self._require_generation(generation)
        if self.status is not status:
            raise TransitionViolation("Deployment is not in the required lifecycle state.")

    def _require_claim(
        self, generation: int, claim_token: UUID, now: datetime, status: ApplicationDeploymentStatus
    ) -> None:
        self._require_status(generation, status)
        _aware(now, "claim observation time")
        if (
            not isinstance(claim_token, UUID)
            or claim_token != self.claim_token
            or self.claim_expires_at is None
            or self.claim_expires_at <= now
        ):
            raise TransitionViolation("Deployment worker claim is missing, stale, or expired.")

    @staticmethod
    def _validate_claim_input(claim_token: UUID, claim_expires_at: datetime, now: datetime) -> None:
        if not isinstance(claim_token, UUID):
            raise DomainError("Deployment claim token is invalid.")
        _aware(claim_expires_at, "claim expiration")
        if claim_expires_at <= now:
            raise DomainError("Deployment worker claim must expire in the future.")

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
                    self.provider_reference,
                    self.external_workflow_run_id,
                    self.next_observation_at,
                    self.endpoint,
                    self.failure_code,
                )
            ):
                raise DomainError("A requested deployment cannot have provider state.")
        elif self.status is ApplicationDeploymentStatus.DEPLOYING:
            if (
                self.attempts < 1
                or self.started_at is None
                or self.provider_reference is None
                or (
                    self.execution_strategy is ApplicationDeploymentExecutionStrategy.HUB_MANAGED
                    and (self.claim_token is None or self.claim_expires_at is None)
                )
                or (
                    self.execution_strategy
                    is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                    and (self.claim_token is not None or self.next_observation_at is None)
                )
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
                or self.provider_reference is None
                or self.endpoint is None
                or self.endpoint_observed_at is None
                or any(
                    value is not None
                    for value in (self.ready_at, self.completed_at, self.failure_code)
                )
                or (
                    self.execution_strategy
                    is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                    and (
                        self.external_workflow_run_id is None
                        or self.next_observation_at is None
                        or self.claim_token is not None
                    )
                )
            ):
                raise DomainError("A deployment requires an endpoint before health verification.")
        elif self.status is ApplicationDeploymentStatus.READY:
            if (
                self.started_at is None
                or self.provider_reference is None
                or self.endpoint is None
                or self.endpoint_observed_at is None
                or self.ready_at is None
                or self.ready_at < self.endpoint_observed_at
                or self.completed_at is not None
                or self.failure_code is not None
                or self.claim_token is not None
                or self.claim_expires_at is not None
                or self.next_observation_at is not None
                or (
                    self.execution_strategy
                    is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                    and self.external_workflow_run_id is None
                )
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
                or self.claim_token is not None
                or self.claim_expires_at is not None
                or self.next_observation_at is not None
                or (self.started_at is None and self.provider_reference is not None)
                or (self.started_at is not None and self.provider_reference is None)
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
                or self.claim_token is not None
                or self.claim_expires_at is not None
                or (self.started_at is None and self.provider_reference is not None)
                or (self.started_at is not None and self.provider_reference is None)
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
                or (self.claim_token is None) != (self.claim_expires_at is None)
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
                or self.claim_token is not None
                or self.claim_expires_at is not None
            ):
                raise DomainError("A deleted deployment must have confirmed provider cleanup.")
