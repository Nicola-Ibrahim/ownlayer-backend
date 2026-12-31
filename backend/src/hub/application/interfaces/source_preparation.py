"""Persistence contracts for accepted repository source inspections."""

from abc import ABC, abstractmethod
from datetime import datetime
from uuid import UUID

from hub.domain.source_control.source_preparation import SourcePreparation


class SourcePreparationRepository(ABC):
    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def get(self, *, project_id: UUID, preparation_id: UUID) -> SourcePreparation | None: ...

    @abstractmethod
    async def get_for_update(
        self, *, project_id: UUID, preparation_id: UUID
    ) -> SourcePreparation | None: ...

    @abstractmethod
    async def get_active(
        self, *, project_id: UUID, repository_id: UUID
    ) -> SourcePreparation | None: ...

    @abstractmethod
    async def add(self, preparation: SourcePreparation) -> bool: ...

    @abstractmethod
    async def save(self, preparation: SourcePreparation, *, expected_version: int) -> bool: ...
