"""Persistence contract for project onboarding state."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from hub.domain.hosting.blueprint import HostingBlueprint, HostingBlueprintParameters
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.infrastructure.server import CustomerVps
from hub.domain.infrastructure.server_configuration import ServerConfigurationOperation
from hub.domain.projects.project import Project
from hub.domain.services.service import Service
from hub.domain.source_control.repository import ConnectedRepository
from hub.domain.source_control.source_preparation import SourceInspection, SourcePreparation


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


class HostingAccess(Protocol):
    """Load detached hosting state and persist transitions in short ACTION scopes."""

    async def get_project(self, project_id: UUID) -> Project | None: ...

    async def get_onboarding(self, project_id: UUID) -> ProjectOnboarding | None: ...

    async def get_service(self, *, project_id: UUID, service_id: UUID) -> Service | None: ...

    async def get_repository(
        self, *, project_id: UUID, repository_id: UUID
    ) -> ConnectedRepository | None: ...

    async def get_source_preparation(
        self, *, project_id: UUID, preparation_id: UUID
    ) -> SourcePreparation | None: ...

    async def save_onboarding(
        self, onboarding: ProjectOnboarding, *, expected_revision: int
    ) -> bool: ...

    async def get_server_deployment_context(
        self, *, organization_id: UUID, server_id: UUID
    ) -> tuple[CustomerVps, bytes | None, str | None] | None: ...

    async def get_server_configuration(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerConfigurationOperation | None: ...
