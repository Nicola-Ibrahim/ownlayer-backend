"""Persistence contract for project onboarding state."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING
from uuid import UUID

from hub.domain.hosting.onboarding import ProjectOnboarding

if TYPE_CHECKING:
    pass


class ProjectOnboardingRepository(ABC):
    @abstractmethod
    async def get(self, *, project_id: UUID) -> ProjectOnboarding | None: ...

    @abstractmethod
    async def get_for_update(self, *, project_id: UUID) -> ProjectOnboarding | None: ...

    @abstractmethod
    async def add(self, onboarding: ProjectOnboarding) -> bool: ...

    @abstractmethod
    async def save(self, onboarding: ProjectOnboarding, *, expected_revision: int) -> bool: ...
