"""Persistence and provider ports plus validated GitHub delivery records."""

import re
from abc import ABC, abstractmethod
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentStatus,
    ApplicationEndpoint,
)
from hub.domain.delivery.target import ApplicationDeploymentTarget
from hub.domain.environments.instance import EnvironmentInstance
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.services.active_release import ActiveServiceRelease
from ownlayer_contracts import (
    ExecutionMessage,
)
from ownlayer_contracts.resources import DatabaseRuntimeContext, DatabaseRuntimeContextRequest

if TYPE_CHECKING:
    pass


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
    async def dispatch(self, deployment: ApplicationDeployment) -> str | None: ...

    @abstractmethod
    async def observe(self, deployment: ApplicationDeployment) -> ExternalDeploymentObservation: ...


@dataclass(frozen=True, slots=True)
class ApplicationDeploymentClaim:
    deployment: ApplicationDeployment
    claim_token: UUID

    def __post_init__(self) -> None:
        if (
            self.deployment.claim_token != self.claim_token
            or self.deployment.claim_expires_at is None
        ):
            raise ValueError("Deployment claim must match an active aggregate claim")


@dataclass(frozen=True, slots=True)
class ApplicationDeploymentClaimCandidate:
    deployment: ApplicationDeployment
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class ApplicationDeploymentTransitionCandidate:
    deployment: ApplicationDeployment
    observed_at: datetime
    environment: EnvironmentInstance | None = None
    service_id: UUID | None = None
    onboarding: ProjectOnboarding | None = None
    active_release: ActiveServiceRelease | None = None


class ApplicationDeploymentExecutionRepository(ABC):
    """Durable worker claims with database fencing and short transactions."""

    @abstractmethod
    async def claim_candidate(
        self, *, deployment_id: UUID, generation: int
    ) -> ApplicationDeploymentClaimCandidate | None: ...

    @abstractmethod
    async def persist_claim(
        self, *, expected: ApplicationDeploymentClaimCandidate, deployment: ApplicationDeployment
    ) -> ApplicationDeploymentClaim | None: ...

    @abstractmethod
    async def transition_candidate(
        self, claim: ApplicationDeploymentClaim
    ) -> ApplicationDeploymentTransitionCandidate | None: ...

    @abstractmethod
    async def persist_transition(
        self,
        *,
        claim: ApplicationDeploymentClaim,
        expected: ApplicationDeploymentTransitionCandidate,
        deployment: ApplicationDeployment,
        available_at: datetime | None,
        environment: EnvironmentInstance | None = None,
        log_content: str | None = None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_deployments(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]: ...

    @abstractmethod
    async def external_candidate(
        self, *, deployment_id: UUID, generation: int
    ) -> ApplicationDeploymentTransitionCandidate | None: ...

    @abstractmethod
    async def persist_external_transition(
        self,
        *,
        expected: ApplicationDeploymentTransitionCandidate,
        deployment: ApplicationDeployment,
        next_observation_at: datetime | None,
        active_release: ActiveServiceRelease | None = None,
        onboarding: ProjectOnboarding | None = None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_external_deployments(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]: ...


class PreviewApplicationDeploymentScheduled(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    environment_id: UUID
    status: ApplicationDeploymentStatus
    generation: int


class PreviewApplicationDeploymentExecution(ABC):
    @abstractmethod
    async def schedule(
        self,
        *,
        project_id: UUID,
        environment_id: UUID,
        build_id: UUID,
        target: ApplicationDeploymentTarget,
    ) -> PreviewApplicationDeploymentScheduled | None: ...

    @abstractmethod
    async def recoverable(self, *, now: datetime, limit: int) -> tuple[ExecutionMessage, ...]: ...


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
        deployment: ApplicationDeployment,
        environment: EnvironmentInstance | None,
    ) -> DeploymentRuntimeEnvironment: ...


class DeploymentDatabaseContextReader(ABC):
    @abstractmethod
    async def get(self, request: DatabaseRuntimeContextRequest) -> DatabaseRuntimeContext: ...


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
        self, deployment: ApplicationDeployment, runtime_environment: DeploymentRuntimeEnvironment
    ) -> ApplicationEndpoint: ...

    @abstractmethod
    async def healthy(self, deployment: ApplicationDeployment) -> bool: ...

    @abstractmethod
    async def retire_superseded(self, deployment: ApplicationDeployment) -> bool: ...

    @abstractmethod
    async def delete(self, deployment: ApplicationDeployment) -> bool: ...

    @abstractmethod
    async def logs(self, deployment: ApplicationDeployment) -> str: ...
