"""Persistence contract for project onboarding state."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from hub.domain.hosting.blueprint import HostingBlueprint, HostingBlueprintParameters
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.services.service import Service
from hub.domain.source_control.source_preparation import SourceInspection

if TYPE_CHECKING:
    pass


@dataclass(frozen=True, slots=True)
class GeneratedConfigurationFile:
    path: str
    content: str


class HostingConfigurationRenderer(ABC):
    """Render the selected immutable blueprint into reviewed repository files."""

    @abstractmethod
    def render(
        self,
        *,
        blueprint: HostingBlueprint,
        service: Service,
        parameters: HostingBlueprintParameters,
        source_inspection: SourceInspection,
    ) -> tuple[GeneratedConfigurationFile, ...]: ...


class ProjectOnboardingRepository(ABC):
    @abstractmethod
    async def get(self, *, project_id: UUID) -> ProjectOnboarding | None: ...

    @abstractmethod
    async def get_for_update(self, *, project_id: UUID) -> ProjectOnboarding | None: ...

    @abstractmethod
    async def add(self, onboarding: ProjectOnboarding) -> bool: ...

    @abstractmethod
    async def save(self, onboarding: ProjectOnboarding, *, expected_revision: int) -> bool: ...
