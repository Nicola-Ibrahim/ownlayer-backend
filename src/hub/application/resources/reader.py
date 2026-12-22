"""Resource read contracts and committed operation progress subscription."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING
from uuid import UUID

from hub.application.interfaces.resources import ResourceConnectionSecret
from hub.domain.resources.resource import ResourceStatus

if TYPE_CHECKING:
    from hub.application.resources.get_resource import GetResourceResult
    from hub.application.resources.get_resource_operation import GetResourceOperationResult
    from hub.application.resources.list_resources import ListResourcesResult


class ResourceReader(ABC):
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
    async def connection(
        self, *, project_id: UUID, resource_id: UUID
    ) -> ResourceConnectionSecret | None: ...
