"""Rearm durable Worker-owned image build executions."""

from datetime import timedelta

from worker.jobs.builds.execution_contracts import WorkerImageBuildExecutionRepository


class RecoverImageBuildExecutionsJob:
    def __init__(self, repository: WorkerImageBuildExecutionRepository) -> None:
        self._repository = repository

    async def execute(self, *, cooldown: timedelta) -> int:
        return await self._repository.recover_due(cooldown=cooldown)
