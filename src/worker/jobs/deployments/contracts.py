"""Persistence and provider ports plus validated GitHub delivery records."""

import re
from abc import ABC, abstractmethod
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentContextRequest,
    DeploymentEndpointContext,
    DeploymentRuntimeContext,
    DeploymentRuntimeContextRequest,
    PreviewDeploymentScheduleResult,
)
from ownlayer_contracts.resources import DatabaseRuntimeContext, DatabaseRuntimeContextRequest


class ExternalDeploymentObservation(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    status: Literal["not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"]
    endpoint: DeploymentEndpointContext | None = None
    observed_at: datetime

    @classmethod
    def from_provider(
        cls,
        *,
        run_id: str | None,
        status: Literal[
            "not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"
        ],
        endpoint: DeploymentEndpointContext | None,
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
    async def dispatch(self, deployment: CustomerWorkflowDeploymentContext) -> str | None: ...

    @abstractmethod
    async def observe(
        self, deployment: CustomerWorkflowDeploymentContext
    ) -> ExternalDeploymentObservation: ...


class CustomerWorkflowDeploymentContextReader(ABC):
    @abstractmethod
    async def get(
        self, request: CustomerWorkflowDeploymentContextRequest
    ) -> CustomerWorkflowDeploymentContext: ...


class PreviewApplicationDeploymentExecution(ABC):
    @abstractmethod
    async def schedule(
        self,
        *,
        project_id: UUID,
        environment_id: UUID,
        build_id: UUID,
    ) -> PreviewDeploymentScheduleResult: ...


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
    execution_context: DeploymentRuntimeContext | None = field(default=None, repr=False)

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
        deployment_id: UUID,
        generation: int,
    ) -> DeploymentRuntimeEnvironment: ...


class DeploymentRuntimeContextReader(ABC):
    @abstractmethod
    async def get(self, request: DeploymentRuntimeContextRequest) -> DeploymentRuntimeContext: ...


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


@dataclass(frozen=True, slots=True)
class DeploymentRetryPolicy:
    """Bounded retry timing for Worker-owned provider attempts."""

    max_attempts: int = 3
    base_delay_seconds: int = 2
    maximum_delay_seconds: int = 60

    def __post_init__(self) -> None:
        if (
            any(
                isinstance(value, bool) or not isinstance(value, int) or value < 1
                for value in (
                    self.max_attempts,
                    self.base_delay_seconds,
                    self.maximum_delay_seconds,
                )
            )
            or self.base_delay_seconds > self.maximum_delay_seconds
        ):
            raise ValueError("Deployment retry policy values are invalid")

    def permits(self, *, attempts: int, retryable: bool) -> bool:
        if (
            isinstance(attempts, bool)
            or not isinstance(attempts, int)
            or attempts < 0
            or not isinstance(retryable, bool)
        ):
            raise ValueError("Deployment retry decision inputs are invalid")
        return retryable and attempts < self.max_attempts

    def delay_after(self, *, attempts: int) -> timedelta:
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            raise ValueError("Deployment retry attempt count is invalid")
        seconds = self.base_delay_seconds
        remaining_doublings = attempts - 1
        while remaining_doublings and seconds < self.maximum_delay_seconds:
            seconds = min(self.maximum_delay_seconds, seconds * 2)
            remaining_doublings -= 1
        return timedelta(seconds=seconds)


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
        self,
        context: DeploymentRuntimeContext,
        runtime_environment: DeploymentRuntimeEnvironment,
    ) -> DeploymentEndpointContext: ...

    @abstractmethod
    async def healthy(self, context: DeploymentRuntimeContext) -> bool: ...

    @abstractmethod
    async def retire_superseded(self, context: DeploymentRuntimeContext) -> bool: ...

    @abstractmethod
    async def delete(self, context: DeploymentRuntimeContext) -> bool: ...

    @abstractmethod
    async def logs(self, context: DeploymentRuntimeContext) -> str: ...
