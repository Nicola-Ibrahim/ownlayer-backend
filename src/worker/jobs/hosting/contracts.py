"""Worker contracts for generating customer hosting configuration."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from uuid import UUID

from hub.domain.hosting.blueprint import HostingBlueprint, HostingBlueprintParameters
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.infrastructure.server import CustomerVps
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.projects.project import Project
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlConnection
from hub.domain.source_control.repository import ConnectedRepository
from hub.domain.source_control.source_preparation import SourceInspection
from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
)


@dataclass(frozen=True, slots=True)
class GeneratedConfigurationFile:
    path: str
    content: str


class HostingConfigurationRenderer(ABC):
    @abstractmethod
    def render(
        self,
        *,
        blueprint: HostingBlueprint,
        service: Service,
        parameters: HostingBlueprintParameters,
        source_inspection: SourceInspection,
    ) -> tuple[GeneratedConfigurationFile, ...]: ...


@dataclass(frozen=True, slots=True)
class HostingDeliveryContext:
    repository: ConnectedRepository
    connection: SourceControlConnection


@dataclass(frozen=True, slots=True)
class HostingConfigurationPublicationContext:
    onboarding: ProjectOnboarding
    project: Project
    service: Service
    repository: ConnectedRepository
    connection: SourceControlConnection
    source_inspection: SourceInspection


@dataclass(frozen=True, slots=True)
class HostingServerConfiguration:
    server: CustomerVps
    operation_id: UUID | None
    generation: int | None
    status: ServerConfigurationStatus | None


@dataclass(frozen=True, slots=True)
class HostingDeliveryConfigurationContext:
    onboarding: ProjectOnboarding
    project: Project
    repository: ConnectedRepository
    connection: SourceControlConnection
    servers: tuple[HostingServerConfiguration, HostingServerConfiguration]


class HostingServerCredentialContextReader(ABC):
    @abstractmethod
    async def get(
        self, request: HostingServerCredentialContextRequest
    ) -> HostingServerCredentialContext: ...


class HostingDeliveryExecution(ABC):
    """Persistence operations for asynchronous delivery configuration work."""

    @abstractmethod
    async def load_disconnection(
        self, *, project_id: UUID, revision: int
    ) -> HostingDeliveryContext | None: ...

    @abstractmethod
    async def complete_disconnection(self, *, project_id: UUID, revision: int) -> bool: ...

    @abstractmethod
    async def fail_disconnection(self, *, project_id: UUID, revision: int, code: str) -> None: ...

    @abstractmethod
    async def load_configuration_publication(
        self, *, project_id: UUID, revision: int
    ) -> HostingConfigurationPublicationContext | None: ...

    @abstractmethod
    async def complete_configuration_publication(
        self,
        *,
        project_id: UUID,
        revision: int,
        pull_request_number: int,
        branch: str,
        pull_request_url: str,
        head_commit_sha: str,
    ) -> bool: ...

    @abstractmethod
    async def fail_configuration_publication(
        self, *, project_id: UUID, revision: int, code: str
    ) -> None: ...

    @abstractmethod
    async def load_delivery_configuration(
        self, *, project_id: UUID, revision: int
    ) -> HostingDeliveryConfigurationContext | None: ...

    @abstractmethod
    async def complete_delivery_configuration(self, *, project_id: UUID, revision: int) -> bool: ...

    @abstractmethod
    async def fail_delivery_configuration(
        self, *, project_id: UUID, revision: int, code: str
    ) -> None: ...
