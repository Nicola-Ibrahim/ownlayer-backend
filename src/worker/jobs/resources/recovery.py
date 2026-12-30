"""Repair durable resource wake-ups after lost messages or expired claims."""

from datetime import timedelta

from ownlayer_contracts.resources import (
    resource_operation,
)
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.resources.contracts import ResourceExecutionRepository


class RecoverResourceOperationsJob:
    def __init__(
        self, repository: ResourceExecutionRepository | None, outbox: OutboxRecovery
    ) -> None:
        self._repository = repository
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        if self._repository is None:
            return 0
        recoverable = await self._repository.recoverable_operation_ids()
        messages = tuple(
            resource_operation(operation_id, attempt) for operation_id, attempt in recoverable
        )
        return await self._outbox.rearm(messages, cooldown=cooldown)
