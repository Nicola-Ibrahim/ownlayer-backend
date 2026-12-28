"""Persistence and provider ports plus validated GitHub delivery records."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from threading import Event, Lock
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.delivery import GitHubSourceArchive
from hub.domain.delivery.build import Build
from hub.domain.delivery.deployment import (
    ApplicationEndpoint,
    Deployment,
)
from hub.domain.environments.instance import EnvironmentInstance
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.services.active_release import ActiveServiceRelease

if TYPE_CHECKING:
    pass


class ImageBuildFailure(Exception):
    """Safe provider failure data; never carries raw builder output or credentials."""

    def __init__(self, code: str, *, retryable: bool, log_content: str = "") -> None:
        self.code = code
        self.retryable = retryable
        self.log_content = log_content
        super().__init__(code)


class BuildExecutionCancelled(Exception):
    """The durable worker claim was revoked while provider work was running."""


class BuildCancellation:
    """Thread-safe cancellation signal with a callback for interrupting blocking I/O."""

    def __init__(self) -> None:
        self._event = Event()
        self._lock = Lock()
        self._callbacks: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            try:
                callback()
            except Exception:
                continue

    def on_cancel(self, callback: Callable[[], None]) -> None:
        if not callable(callback):
            raise TypeError("Cancellation callback must be callable.")
        with self._lock:
            if not self._event.is_set():
                self._callbacks.append(callback)
                return
        callback()


class BuildSourceFailure(Exception):
    """Safe source-provider failure without token, URL, or response-body details."""

    def __init__(self, code: str, *, retryable: bool) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(code)


class ImageBuilder(ABC):
    @abstractmethod
    async def build_and_publish(
        self, build: Build, source_archive: bytes, cancellation: BuildCancellation
    ) -> BuildExecutionOutput: ...


@dataclass(frozen=True, slots=True)
class BuildExecutionOutput:
    image: PublishedImage
    log_content: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.image, PublishedImage)
            or not isinstance(self.log_content, str)
            or len(self.log_content.encode("utf-8")) > 65_536
        ):
            raise ValueError("Build execution output is invalid.")


@dataclass(frozen=True, slots=True)
class BuildClaim:
    build: Build
    claim_token: UUID

    def __post_init__(self) -> None:
        if self.build.claim_token != self.claim_token or self.build.claim_expires_at is None:
            raise ValueError("Build claim must match an active aggregate claim")


@dataclass(frozen=True, slots=True)
class BuildTransitionCandidate:
    build: Build
    observed_at: datetime
    environment: EnvironmentInstance | None = None


@dataclass(frozen=True, slots=True)
class BuildClaimCandidate:
    build: Build
    observed_at: datetime
    environment: EnvironmentInstance | None = None


class BuildExecutionQueue(ABC):
    """Durable worker claims with database-backed fencing and short transactions."""

    @abstractmethod
    async def claim_candidate(
        self, *, build_id: UUID, generation: int
    ) -> BuildClaimCandidate | None: ...

    @abstractmethod
    async def persist_claim(
        self,
        *,
        expected: BuildClaimCandidate,
        build: Build,
        environment: EnvironmentInstance | None = None,
    ) -> BuildClaim | None: ...

    @abstractmethod
    async def transition_candidate(self, claim: BuildClaim) -> BuildTransitionCandidate | None: ...

    @abstractmethod
    async def persist_transition(
        self,
        *,
        claim: BuildClaim,
        expected: BuildTransitionCandidate,
        build: Build,
        retry_at: datetime | None,
        environment: EnvironmentInstance | None = None,
        build_log: str | None = None,
        preview_deployment_handoff: bool = False,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_builds(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]: ...

    @abstractmethod
    async def external_candidate(
        self, *, build_id: UUID, generation: int
    ) -> BuildTransitionCandidate | None: ...

    @abstractmethod
    async def persist_external_transition(
        self,
        *,
        expected: BuildTransitionCandidate,
        build: Build,
        next_observation_at: datetime | None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_external_builds(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]: ...

    @abstractmethod
    async def external_cancellation_candidate(
        self, *, build_id: UUID, generation: int
    ) -> BuildTransitionCandidate | None: ...

    @abstractmethod
    async def persist_external_cancellation(
        self, *, expected: BuildTransitionCandidate, build: Build
    ) -> bool: ...

    @abstractmethod
    async def recoverable_external_cancellations(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]: ...


class BuildSourceProvider(ABC):
    @abstractmethod
    async def source_archive(self, build: Build) -> GitHubSourceArchive: ...


class ExternalBuildObservation(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    status: Literal["not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"]
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    image_repository: str | None = Field(default=None, min_length=1, max_length=512)
    observed_at: datetime

    @classmethod
    def from_provider(
        cls,
        *,
        run_id: str | None,
        status: Literal[
            "not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"
        ],
        image_digest: str | None,
        observed_at: datetime,
        image_repository: str | None = None,
    ) -> ExternalBuildObservation:
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("An external build observation requires an aware timestamp")
        if status == "succeeded" and (
            run_id is None or image_digest is None or image_repository is None
        ):
            raise ValueError(
                "A successful external build requires a run, image repository, and immutable digest"
            )
        if status == "failed" and run_id is None:
            raise ValueError("A failed external build requires a confirmed workflow run")
        if status == "not_found" and run_id is not None:
            raise ValueError("A missing external build cannot report a workflow run")
        if status in {"queued", "in_progress", "awaiting_result"} and run_id is None:
            raise ValueError("An active external build requires a confirmed workflow run")
        if status != "succeeded" and (image_digest or image_repository):
            raise ValueError("A nonterminal external build cannot report an image digest")
        return cls(
            run_id=run_id,
            status=status,
            image_digest=image_digest,
            image_repository=image_repository,
            observed_at=observed_at,
        )


class CustomerWorkflowBuildProvider(ABC):
    """Dispatch and observe customer-owned build workflows outside transactions."""

    @abstractmethod
    async def dispatch(self, build: Build) -> str | None: ...

    @abstractmethod
    async def observe(self, build: Build) -> ExternalBuildObservation: ...

    @abstractmethod
    async def cancel(self, build: Build) -> bool:
        """Cancel an active provider run; return true only after a terminal observation."""
        ...


class ExternalDeploymentObservation(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    status: Literal["not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"]
    endpoint: ApplicationEndpoint | None = None
    observed_at: datetime

    @classmethod
    def from_provider(
        cls,
        *,
        run_id: str | None,
        status: Literal[
            "not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"
        ],
        endpoint: ApplicationEndpoint | None,
        observed_at: datetime,
    ) -> ExternalDeploymentObservation:
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("An external deployment observation requires an aware timestamp")
        if (
            status
            in {
                "queued",
                "in_progress",
                "awaiting_result",
                "succeeded",
                "failed",
            }
            and run_id is None
        ):
            raise ValueError("An observed external deployment requires its workflow run")
        if status == "succeeded" and endpoint is None:
            raise ValueError("A successful deployment requires a verified endpoint")
        if status != "succeeded" and endpoint is not None:
            raise ValueError("Only a successful deployment can report an endpoint")
        if status == "not_found" and run_id is not None:
            raise ValueError("A missing external deployment cannot report a workflow run")
        return cls(run_id=run_id, status=status, endpoint=endpoint, observed_at=observed_at)


class CustomerWorkflowDeploymentProvider(ABC):
    """Dispatch and observe customer-owned deployment workflows outside transactions."""

    @abstractmethod
    async def dispatch(self, deployment: Deployment) -> str | None: ...

    @abstractmethod
    async def observe(self, deployment: Deployment) -> ExternalDeploymentObservation: ...


class ExternalBuildProviderFailure(Exception):
    """Safe provider failure data for customer-owned build execution."""

    def __init__(
        self,
        code: str,
        *,
        retryable: bool,
        side_effect_may_have_started: bool = False,
    ) -> None:
        if not isinstance(code, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code) is None:
            raise ValueError("External build failure code is invalid")
        self.code = code
        self.retryable = retryable
        self.side_effect_may_have_started = side_effect_may_have_started
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class DeploymentClaim:
    deployment: Deployment
    claim_token: UUID

    def __post_init__(self) -> None:
        if (
            self.deployment.claim_token != self.claim_token
            or self.deployment.claim_expires_at is None
        ):
            raise ValueError("Deployment claim must match an active aggregate claim")


@dataclass(frozen=True, slots=True)
class DeploymentClaimCandidate:
    deployment: Deployment
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class DeploymentTransitionCandidate:
    deployment: Deployment
    observed_at: datetime
    environment: EnvironmentInstance | None = None
    service_id: UUID | None = None
    onboarding: ProjectOnboarding | None = None
    active_release: ActiveServiceRelease | None = None


class DeploymentExecutionQueue(ABC):
    """Durable worker claims with database fencing and short transactions."""

    @abstractmethod
    async def claim_candidate(
        self, *, deployment_id: UUID, generation: int
    ) -> DeploymentClaimCandidate | None: ...

    @abstractmethod
    async def persist_claim(
        self, *, expected: DeploymentClaimCandidate, deployment: Deployment
    ) -> DeploymentClaim | None: ...

    @abstractmethod
    async def transition_candidate(
        self, claim: DeploymentClaim
    ) -> DeploymentTransitionCandidate | None: ...

    @abstractmethod
    async def persist_transition(
        self,
        *,
        claim: DeploymentClaim,
        expected: DeploymentTransitionCandidate,
        deployment: Deployment,
        available_at: datetime | None,
        environment: EnvironmentInstance | None = None,
        log_content: str | None = None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_deployments(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]: ...

    @abstractmethod
    async def external_candidate(
        self, *, deployment_id: UUID, generation: int
    ) -> DeploymentTransitionCandidate | None: ...

    @abstractmethod
    async def persist_external_transition(
        self,
        *,
        expected: DeploymentTransitionCandidate,
        deployment: Deployment,
        next_observation_at: datetime | None,
        active_release: ActiveServiceRelease | None = None,
        onboarding: ProjectOnboarding | None = None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_external_deployments(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]: ...


@dataclass(frozen=True, slots=True)
class DeploymentDatabaseNetwork:
    resource_id: UUID
    installation_id: UUID
    generation: int
    target_id: str
    provider_id: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.resource_id, UUID)
            or not isinstance(self.installation_id, UUID)
            or isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 1
            or not isinstance(self.target_id, str)
            or not self.target_id
            or not isinstance(self.provider_id, str)
            or self.provider_id != f"dh-{self.installation_id.hex[:8]}-{self.resource_id.hex}"
        ):
            raise ValueError("Deployment database network identity is invalid")

    @property
    def network_alias(self) -> str:
        return f"postgres-{self.resource_id.hex}"


@dataclass(frozen=True, slots=True)
class DeploymentRuntimeEnvironment:
    variables: tuple[tuple[str, str], ...] = field(repr=False)
    database_networks: tuple[DeploymentDatabaseNetwork, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.variables, tuple)
            or any(
                not isinstance(item, tuple)
                or len(item) != 2
                or not isinstance(item[0], str)
                or not isinstance(item[1], str)
                for item in self.variables
            )
            or len({name for name, _ in self.variables}) != len(self.variables)
            or not isinstance(self.database_networks, tuple)
            or any(
                not isinstance(item, DeploymentDatabaseNetwork) for item in self.database_networks
            )
            or len({item.resource_id for item in self.database_networks})
            != len(self.database_networks)
            or len(self.database_networks) > 1
        ):
            raise ValueError("Deployment runtime environment is invalid")


class DeploymentRuntimeEnvironmentReader(ABC):
    @abstractmethod
    async def resolve(
        self,
        *,
        deployment: Deployment,
        environment: EnvironmentInstance | None,
    ) -> DeploymentRuntimeEnvironment: ...


class DeploymentEffectGuard(ABC):
    @abstractmethod
    def __call__(self, deployment_id: UUID) -> AbstractAsyncContextManager[bool]: ...


class DeploymentProviderFailure(Exception):
    """Safe provider failure data without raw output, endpoints, or credentials."""

    def __init__(self, code: str, *, retryable: bool) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(code)


class ExternalDeploymentProviderFailure(Exception):
    """Safe provider failure data for customer-owned deployment execution."""

    def __init__(
        self,
        code: str,
        *,
        retryable: bool,
        side_effect_may_have_started: bool = False,
    ) -> None:
        if not isinstance(code, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code) is None:
            raise ValueError("External deployment failure code is invalid")
        self.code = code
        self.retryable = retryable
        self.side_effect_may_have_started = side_effect_may_have_started
        super().__init__(code)


class ContainerDeploymentProvider(ABC):
    @abstractmethod
    async def deploy(
        self, deployment: Deployment, runtime_environment: DeploymentRuntimeEnvironment
    ) -> ApplicationEndpoint: ...

    @abstractmethod
    async def healthy(self, deployment: Deployment) -> bool: ...

    @abstractmethod
    async def retire_superseded(self, deployment: Deployment) -> bool: ...

    @abstractmethod
    async def delete(self, deployment: Deployment) -> bool: ...

    @abstractmethod
    async def logs(self, deployment: Deployment) -> str: ...


@dataclass(frozen=True, slots=True)
class PublishedImage:
    registry: str
    image_repository: str
    digest: str
