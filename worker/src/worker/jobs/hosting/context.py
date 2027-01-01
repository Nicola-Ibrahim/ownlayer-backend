"""Read current hosting execution inputs from the Worker database boundary."""

from collections.abc import Awaitable

from pydantic import BaseModel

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
from worker.errors import WorkerFailure
from worker.jobs.hosting.contracts import (
    HostingExecutionContextReader,
    HostingServerCredentialContextReader,
)
from worker.persistence.execution_contexts import (
    SQLAlchemyWorkerExecutionContexts,
    WorkerExecutionContextUnavailable,
)


class WorkerHostingServerCredentialContextReader(HostingServerCredentialContextReader):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def get(
        self, request: HostingServerCredentialContextRequest
    ) -> HostingServerCredentialContext:
        try:
            return await self._contexts.hosting_server_credential(request)
        except WorkerExecutionContextUnavailable as error:
            raise WorkerFailure(
                "hosting_context_rejected",
                "Hosting server context is no longer current",
                kind="conflict",
            ) from error


class WorkerHostingExecutionContextReader(HostingExecutionContextReader):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def load_disconnection(
        self, request: HostingExecutionContextRequest
    ) -> HostingDisconnectionExecutionContext:
        return await self._read(self._contexts.hosting_disconnection(request))

    async def load_configuration_publication(
        self, request: HostingExecutionContextRequest
    ) -> HostingConfigurationPublicationExecutionContext:
        return await self._read(self._contexts.hosting_configuration_publication(request))

    async def load_delivery_configuration(
        self, request: HostingExecutionContextRequest
    ) -> HostingDeliveryConfigurationExecutionContext:
        return await self._read(self._contexts.hosting_delivery_configuration(request))

    @staticmethod
    async def _read[ContextT: BaseModel](operation: Awaitable[ContextT]) -> ContextT:
        try:
            return await operation
        except WorkerExecutionContextUnavailable as error:
            raise WorkerFailure(
                "hosting_execution_changed",
                "Accepted hosting execution is no longer current",
                kind="conflict",
            ) from error
