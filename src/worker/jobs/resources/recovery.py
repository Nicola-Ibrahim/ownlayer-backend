"""Repair durable resource wake-ups after lost messages or expired claims."""

from datetime import timedelta

from hub.messages.infrastructure import resource_operation
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.resources.contracts import ProvisioningQueue


class RecoverResourceOperationsJob:
    def __init__(self, queue: ProvisioningQueue | None, outbox: OutboxRecovery) -> None:
        self._queue = queue
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        if self._queue is None:
            return 0
        recoverable = await self._queue.recoverable_operation_ids()
        messages = tuple(
            resource_operation(operation_id, attempt) for operation_id, attempt in recoverable
        )
        return await self._outbox.rearm(messages, cooldown=cooldown)
