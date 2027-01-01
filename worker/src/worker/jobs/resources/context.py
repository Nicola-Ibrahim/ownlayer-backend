"""Read the current, fenced resource execution inputs from PostgreSQL."""

from ownlayer_contracts.resources import ResourceExecutionContext, ResourceExecutionContextRequest
from worker.jobs.resources.contracts import ResourceExecutionContextReader
from worker.persistence.execution_contexts import SQLAlchemyWorkerExecutionContexts


class WorkerResourceExecutionContextReader(ResourceExecutionContextReader):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def get(self, request: ResourceExecutionContextRequest) -> ResourceExecutionContext:
        return await self._contexts.resource(request)
