"""Persistence port for deployable project services."""

from abc import ABC, abstractmethod
from typing import Literal
from uuid import UUID

from hub.domain.services.active_release import ActiveServiceRelease
from hub.domain.services.service import Service


class ServiceRepository(ABC):
    @abstractmethod
    async def list_active_releases(
        self, *, project_id: UUID, service_ids: tuple[UUID, ...]
    ) -> tuple[ActiveServiceRelease, ...]: ...

    @abstractmethod
    async def activate_release(self, release: ActiveServiceRelease) -> bool: ...

    @abstractmethod
    async def get(self, *, project_id: UUID, service_id: UUID) -> Service | None: ...

    @abstractmethod
    async def get_for_update(self, *, project_id: UUID, service_id: UUID) -> Service | None: ...

    @abstractmethod
    async def list(
        self,
        *,
        project_id: UUID,
        user_id: UUID,
        visibility: Literal["all", "assigned"],
        after: UUID | None = None,
        limit: int | None = None,
    ) -> tuple[Service, ...]: ...

    @abstractmethod
    async def add(self, service: Service) -> bool: ...

    @abstractmethod
    async def save(self, service: Service, *, expected_revision: int) -> bool: ...
