"""Application contracts grouped by capability."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from hub.domain.resources.capacity import Capacity, ResourceAdmission
from hub.domain.resources.idempotency import IdempotencyKey
from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.resource import Resource


@dataclass(frozen=True)
class ResourceConnectionSecret:
    resource_id: UUID
    ciphertext: bytes = field(repr=False)
    key_id: str


@dataclass(frozen=True, slots=True)
class ResourceRequestReplay:
    request_hash: str
    resource_id: UUID
    operation: ResourceOperation | None


class ResourceRepository(ABC):
    """Resource aggregate persistence used by application use cases and queries."""

    @abstractmethod
    async def has_active_resources_for_environment(
        self, *, project_id: UUID, environment_id: UUID
    ) -> bool: ...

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
        request_hash: str,
    ) -> None: ...

    @abstractmethod
    async def get_for_update(self, *, resource_id: UUID, shared_lock: bool = False) -> Resource: ...

    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def save_renewal(self, resource: Resource) -> None: ...

    @abstractmethod
    async def load_deletion_operation(
        self, *, resource_id: UUID, resource_generation: int
    ) -> ResourceOperation | None: ...

    @abstractmethod
    async def save_deletion(self, resource: Resource, operation: ResourceOperation) -> None: ...

    @abstractmethod
    async def connection(self, *, resource_id: UUID) -> ResourceConnectionSecret | None: ...
