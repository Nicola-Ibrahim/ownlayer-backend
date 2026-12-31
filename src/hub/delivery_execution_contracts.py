"""Private application entry point for Worker delivery execution."""

from abc import ABC, abstractmethod

from backend_core.result import Result
from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentContextRequest,
    CustomerWorkflowDeploymentResultMessage,
    DeploymentExecutionResultMessage,
    DeploymentRuntimeContext,
    DeploymentRuntimeContextRequest,
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
    ImageBuildExecutionResultMessage,
    PreviewDeploymentScheduleRequest,
    PreviewDeploymentScheduleResult,
)


class DeliveryExecution(ABC):
    @abstractmethod
    async def get_customer_workflow_deployment_context(
        self, request: CustomerWorkflowDeploymentContextRequest
    ) -> Result[CustomerWorkflowDeploymentContext]: ...

    @abstractmethod
    async def schedule_preview_deployment(
        self, request: PreviewDeploymentScheduleRequest
    ) -> Result[PreviewDeploymentScheduleResult]: ...

    @abstractmethod
    async def apply_image_build_execution_result(
        self, message: ImageBuildExecutionResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def apply_deployment_execution_result(
        self, message: DeploymentExecutionResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def apply_customer_workflow_deployment_result(
        self, message: CustomerWorkflowDeploymentResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def get_image_build_execution_context(
        self, request: ImageBuildExecutionContextRequest
    ) -> Result[ImageBuildExecutionContext]: ...

    @abstractmethod
    async def get_deployment_runtime_context(
        self, request: DeploymentRuntimeContextRequest
    ) -> Result[DeploymentRuntimeContext]: ...
