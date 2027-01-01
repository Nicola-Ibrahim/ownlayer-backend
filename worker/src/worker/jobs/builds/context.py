"""Read immutable image build inputs directly from Worker database access."""

from ownlayer_contracts.delivery import (
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
)
from worker.errors import WorkerFailure
from worker.jobs.builds.contracts import ImageBuildExecutionContextReader
from worker.persistence.execution_contexts import (
    SQLAlchemyWorkerExecutionContexts,
    WorkerExecutionContextUnavailable,
)


class WorkerImageBuildExecutionContextReader(ImageBuildExecutionContextReader):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def load(self, request: ImageBuildExecutionContextRequest) -> ImageBuildExecutionContext:
        try:
            return await self._contexts.image_build(request)
        except WorkerExecutionContextUnavailable as error:
            raise WorkerFailure(
                "build_execution_stale",
                "Build is no longer current",
                kind="conflict",
            ) from error
        except ValueError as error:
            raise WorkerFailure(
                "build_context_invalid",
                "Stored build context is invalid",
                kind="conflict",
            ) from error
