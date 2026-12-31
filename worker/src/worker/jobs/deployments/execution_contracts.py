"""Worker-owned leases for Backend-approved deployment provider work."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentResultMessage,
    DeploymentEndpointContext,
    DeploymentRuntimeContext,
)


@dataclass(frozen=True, slots=True)
class DeploymentExecutionLease:
    deployment_id: UUID
    project_id: UUID
    environment_id: UUID | None
    generation: int
    expected_version: int
    operation: Literal["deploying", "verifying", "deleting", "workflow"]
    attempt: int
    claim_token: UUID
    started_at: datetime
    provider_workflow_run_id: str | None = None


class WorkerDeploymentExecutionRepository(ABC):
    """Persist provider claims and publish results without accessing Hub tables."""

    @abstractmethod
    async def claim(
        self, context: DeploymentRuntimeContext | CustomerWorkflowDeploymentContext
    ) -> DeploymentExecutionLease | None: ...

    @abstractmethod
    async def heartbeat(self, lease: DeploymentExecutionLease) -> bool: ...

    @abstractmethod
    async def finish(
        self,
        lease: DeploymentExecutionLease,
        *,
        outcome: Literal["succeeded", "failed"],
        endpoint: DeploymentEndpointContext | None = None,
        healthy: bool | None = None,
        provider_absent: bool | None = None,
        failure_code: str | None = None,
        retryable: bool = False,
        log_content: str | None = None,
    ) -> bool: ...

    @abstractmethod
    async def finish_customer_workflow(
        self,
        lease: DeploymentExecutionLease,
        result: CustomerWorkflowDeploymentResultMessage,
        *,
        retryable: bool = False,
    ) -> bool: ...

    @abstractmethod
    async def recover_due(self, *, cooldown_seconds: int, limit: int = 100) -> int: ...


class RecoverDeploymentOperationsJob:
    def __init__(self, repository: WorkerDeploymentExecutionRepository) -> None:
        self._repository = repository

    async def execute(self, *, cooldown_seconds: int, limit: int = 100) -> int:
        return await self._repository.recover_due(
            cooldown_seconds=cooldown_seconds,
            limit=limit,
        )
