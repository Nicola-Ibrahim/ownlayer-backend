"""Private application entry point for Worker hosting observations."""

from abc import ABC, abstractmethod

from backend_core.result import Result
from ownlayer_contracts.delivery import ProductionDeploymentCompletedResultMessage
from ownlayer_contracts.hosting import (
    HostingConfigurationPublicationExecutionContext,
    HostingConfigurationPublicationResultMessage,
    HostingDeliveryConfigurationExecutionContext,
    HostingDisconnectionExecutionContext,
    HostingExecutionContextRequest,
    HostingExecutionResultMessage,
)


class HostingExecution(ABC):
    @abstractmethod
    async def get_hosting_configuration_publication_context(
        self, request: HostingExecutionContextRequest
    ) -> Result[HostingConfigurationPublicationExecutionContext]: ...

    @abstractmethod
    async def get_hosting_delivery_configuration_context(
        self, request: HostingExecutionContextRequest
    ) -> Result[HostingDeliveryConfigurationExecutionContext]: ...

    @abstractmethod
    async def get_hosting_disconnection_context(
        self, request: HostingExecutionContextRequest
    ) -> Result[HostingDisconnectionExecutionContext]: ...

    @abstractmethod
    async def apply_hosting_configuration_publication_result(
        self, message: HostingConfigurationPublicationResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def apply_hosting_delivery_configuration_result(
        self, message: HostingExecutionResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def apply_hosting_delivery_disconnection_result(
        self, message: HostingExecutionResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def apply_production_deployment_completed_result(
        self, message: ProductionDeploymentCompletedResultMessage
    ) -> Result[None]: ...
