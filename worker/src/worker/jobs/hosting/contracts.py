"""Worker-owned hosting provider inputs and ports."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ownlayer_contracts.hosting import (
    HostingConfigurationPublicationExecutionContext,
    HostingDeliveryConfigurationExecutionContext,
    HostingDisconnectionExecutionContext,
    HostingExecutionContextRequest,
)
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
        context: HostingConfigurationPublicationExecutionContext,
    ) -> tuple[GeneratedConfigurationFile, ...]: ...


class HostingServerCredentialContextReader(ABC):
    @abstractmethod
    async def get(
        self, request: HostingServerCredentialContextRequest
    ) -> HostingServerCredentialContext: ...


class HostingExecutionContextReader(ABC):
    @abstractmethod
    async def load_disconnection(
        self, request: HostingExecutionContextRequest
    ) -> HostingDisconnectionExecutionContext: ...

    @abstractmethod
    async def load_configuration_publication(
        self, request: HostingExecutionContextRequest
    ) -> HostingConfigurationPublicationExecutionContext: ...

    @abstractmethod
    async def load_delivery_configuration(
        self, request: HostingExecutionContextRequest
    ) -> HostingDeliveryConfigurationExecutionContext: ...
