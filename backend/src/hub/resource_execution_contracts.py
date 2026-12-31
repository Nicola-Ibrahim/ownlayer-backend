"""Private execution boundary between the Backend facade and resource Workers."""

from abc import ABC, abstractmethod

from backend_core.result import Result
from hub.application.resources.expire_resource_leases import ExpireResourceLeasesResult
from hub.application.resources.request_reconciliation import RequestResourceReconciliationResult
from ownlayer_contracts.resources import (
    DatabaseRuntimeContext,
    DatabaseRuntimeContextRequest,
    ResourceExecutionContext,
    ResourceExecutionContextRequest,
    ResourceExecutionResultMessage,
    ResourceReconciliationRequest,
)


class ResourceExecution(ABC):
    @abstractmethod
    async def expire_resource_leases(self) -> Result[ExpireResourceLeasesResult]: ...

    @abstractmethod
    async def request_resource_reconciliation(
        self, request: ResourceReconciliationRequest
    ) -> Result[RequestResourceReconciliationResult]: ...

    @abstractmethod
    async def get_resource_execution_context(
        self, request: ResourceExecutionContextRequest
    ) -> Result[ResourceExecutionContext]: ...

    @abstractmethod
    async def get_database_runtime_context(
        self, request: DatabaseRuntimeContextRequest
    ) -> Result[DatabaseRuntimeContext]: ...

    @abstractmethod
    async def apply_resource_execution_result(
        self, message: ResourceExecutionResultMessage
    ) -> Result[None]: ...
