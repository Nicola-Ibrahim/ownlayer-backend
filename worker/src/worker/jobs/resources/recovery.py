"""Rearm durable Worker-owned provider executions."""

from worker.jobs.resources.contracts import ResourceExecutionRepository


class RecoverResourceOperationsJob:
    def __init__(self, repository: ResourceExecutionRepository | None) -> None:
        self._repository = repository

    async def execute(self) -> int:
        if self._repository is None:
            return 0
        return await self._repository.recover_due()
