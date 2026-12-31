"""Worker-owned image build leases and their persistence port."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from ownlayer_contracts.delivery import ImageBuildExecutionContext


@dataclass(frozen=True, slots=True)
class ImageBuildExecutionLease:
    build_id: UUID
    project_id: UUID
    generation: int
    expected_version: int
    attempt: int
    execution_strategy: Literal["hub_managed", "customer_github_actions"]
    workflow_run_id: str | None
    workflow_dispatch_started: bool
    claim_token: UUID
    started_at: datetime


class WorkerImageBuildExecutionRepository(ABC):
    """Persist technical claims and publish bounded outcomes without Hub table access."""

    @abstractmethod
    async def accept(self, context: ImageBuildExecutionContext) -> bool | None: ...

    @abstractmethod
    async def claim(
        self,
        *,
        build_id: UUID,
        generation: int,
        attempt: int | None,
        execution_strategy: Literal["hub_managed", "customer_github_actions"],
    ) -> ImageBuildExecutionLease | None: ...

    @abstractmethod
    async def heartbeat(self, lease: ImageBuildExecutionLease) -> bool: ...

    @abstractmethod
    async def finish(
        self,
        lease: ImageBuildExecutionLease,
        *,
        outcome: str,
        image_registry: str | None = None,
        image_repository: str | None = None,
        image_digest: str | None = None,
        external_workflow_run_id: str | None = None,
        failure_code: str | None = None,
        retryable: bool = False,
        build_log: str | None = None,
    ) -> bool: ...

    @abstractmethod
    async def defer_customer_observation(
        self,
        lease: ImageBuildExecutionLease,
        *,
        workflow_run_id: str | None,
        dispatch_started: bool,
        available_at: datetime,
        cancellation_requested: bool = False,
    ) -> bool: ...

    @abstractmethod
    async def recover_due(self, *, cooldown: timedelta, limit: int = 100) -> int: ...
