"""Application contracts grouped by capability."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from hub.domain.resources.capacity import Capacity, ResourceAdmission
from hub.domain.resources.idempotency import IdempotencyKey
from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.resource import Resource, ResourceStatus
from ownlayer_contracts.resources import ProviderResourceObservation

if TYPE_CHECKING:
    from hub.application.resources.get_resource import GetResourceResult
    from hub.application.resources.get_resource_operation import GetResourceOperationResult
    from hub.application.resources.list_resources import ListResourcesResult


@dataclass(frozen=True)
class ResourceConnectionSecret:
    resource_id: UUID
    ciphertext: bytes = field(repr=False)
    key_id: str


@dataclass(frozen=True, slots=True)
class ResourceRequestReplay:
    resource: Resource | None
    operation: ResourceOperation | None
    requested_ttl_seconds: int | None


@dataclass(frozen=True, slots=True)
class ResourceExecutionFacts:
    resource: Resource
    operation: ResourceOperation


class ResourceRepository(ABC):
    """Resource aggregate persistence used by application use cases and queries."""

    @abstractmethod
    async def has_active_resources_for_environment(
        self, *, project_id: UUID, environment_id: UUID
    ) -> bool: ...

    @abstractmethod
    async def list_resources(
        self,
        project_id: UUID,
        after: UUID | None,
        limit: int,
        *,
        status: ResourceStatus | None = None,
    ) -> ListResourcesResult: ...

    @abstractmethod
    async def find_resource(
        self, resource_id: UUID, *, project_id: UUID
    ) -> GetResourceResult | None: ...

    @abstractmethod
    async def find_operation(
        self, operation_id: UUID, *, project_id: UUID
    ) -> GetResourceOperationResult | None: ...

    @abstractmethod
    async def find_execution(self, operation_id: UUID) -> ResourceExecutionFacts | None: ...

    @abstractmethod
    async def get_execution_for_update(
        self, operation_id: UUID
    ) -> ResourceExecutionFacts | None: ...

    @abstractmethod
    async def save_execution_result(
        self, resource: Resource, operation: ResourceOperation
    ) -> None: ...

    @abstractmethod
    async def release_capacity(self, resource_id: UUID, *, at: datetime) -> None: ...

    @abstractmethod
    async def remove_connection(self, resource_id: UUID) -> None: ...

    @abstractmethod
    async def connection(
        self, *, project_id: UUID, resource_id: UUID
    ) -> ResourceConnectionSecret | None: ...

    @abstractmethod
    async def store_connection(self, secret: ResourceConnectionSecret) -> None: ...

    @abstractmethod
    async def initialize_project_quota(self, project_id: UUID, capacity: Capacity) -> None: ...

    @abstractmethod
    async def initialize_target_quota(self, target_id: str, capacity: Capacity) -> None: ...

    @abstractmethod
    async def replay_request(
        self, *, project_id: UUID, actor_id: UUID, route: str, key: IdempotencyKey
    ) -> ResourceRequestReplay | None: ...

    @abstractmethod
    async def lock_admission(
        self,
        *,
        project_id: UUID,
        resource: Resource,
    ) -> ResourceAdmission: ...

    @abstractmethod
    async def add_resource(self, resource: Resource) -> None: ...

    @abstractmethod
    async def add_operation(
        self, operation: ResourceOperation, *, created_at: datetime
    ) -> None: ...

    @abstractmethod
    async def reserve_capacity(self, resource: Resource) -> None: ...

    @abstractmethod
    async def record_idempotent_request(
        self,
        *,
        actor_id: UUID,
        resource: Resource,
        operation_id: UUID,
        route: str,
        key: IdempotencyKey,
        requested_ttl_seconds: int,
    ) -> None: ...

    @abstractmethod
    async def get_for_update(
        self, *, resource_id: UUID, project_id: UUID, shared_lock: bool = False
    ) -> Resource: ...

    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def find_expired_resources(self, *, limit: int) -> tuple[tuple[UUID, UUID], ...]: ...

    @abstractmethod
    async def find_reconciliation_candidates(
        self,
        *,
        observations: tuple[ProviderResourceObservation, ...],
        limit: int,
    ) -> tuple[tuple[UUID, UUID], ...]: ...

    @abstractmethod
    async def save_renewal(self, resource: Resource) -> None: ...

    @abstractmethod
    async def load_deletion_operation(
        self, *, resource_id: UUID, resource_generation: int
    ) -> ResourceOperation | None: ...

    @abstractmethod
    async def load_reconciliation_operation(
        self, *, resource_id: UUID, resource_generation: int
    ) -> ResourceOperation | None: ...

    @abstractmethod
    async def save_deletion(self, resource: Resource, operation: ResourceOperation) -> None: ...

    @abstractmethod
    async def save_reconciliation(
        self, resource: Resource, operation: ResourceOperation
    ) -> None: ...
