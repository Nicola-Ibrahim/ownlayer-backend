"""Persistence contract for project onboarding state."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from hub.domain.hosting.blueprint import HostingBlueprint, HostingBlueprintParameters
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.infrastructure.server import CustomerVps
from hub.domain.infrastructure.server_configuration import ServerConfigurationOperation
from hub.domain.projects.project import Project
from hub.domain.services.service import Service
from hub.domain.source_control.repository import ConnectedRepository
from hub.domain.source_control.source_preparation import SourceInspection, SourcePreparation

if TYPE_CHECKING:
    from identity.contracts import AuthenticatedPrincipal
    from shared.mediator import Command, Query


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
    """Load related hosting state and persist transitions in ACTION scopes."""

    async def get_configuration_context(self, project_id: UUID) -> HostingConfigurationContext: ...

    async def get_delivery_configuration_context(
        self, project_id: UUID
    ) -> tuple[HostingConfigurationContext, tuple[DeliveryServerContext | None, ...]]: ...

    async def save_onboarding(
        self,
        onboarding: ProjectOnboarding,
        *,
        expected_revision: int,
        principal: AuthenticatedPrincipal,
        operation: Command[Any] | Query[Any],
        expected_project: Project | None = None,
        expected_service_configuration_revision: tuple[UUID, int] | None = None,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class HostingConfigurationContext:
    project: Project | None
    onboarding: ProjectOnboarding | None
    service: Service | None
    repository: ConnectedRepository | None
    source_preparation: SourcePreparation | None


@dataclass(frozen=True, slots=True)
class DeliveryServerContext:
    server: CustomerVps
    deployment_credential: bytes | None
    deployment_key_id: str | None
    configuration: ServerConfigurationOperation | None
