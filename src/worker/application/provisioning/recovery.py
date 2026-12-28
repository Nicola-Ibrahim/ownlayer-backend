"""Repair durable resource wake-ups after lost messages or expired claims."""

from datetime import UTC, datetime, timedelta

from hub.application.messages.resources import ResourceOperationRequested
from worker.application.interfaces.outbox import OutboxRecovery
from worker.application.interfaces.provisioning import ProvisioningQueue


class RecoverResourceOperationsHandler:
    def __init__(self, queue: ProvisioningQueue | None, outbox: OutboxRecovery) -> None:
        self._queue = queue
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        if self._queue is None:
            return 0
        recoverable = await self._queue.recoverable_operation_ids()
        messages = tuple(
            ResourceOperationRequested(operation_id, attempt)
            for operation_id, attempt in recoverable
        )
        return await self._outbox.rearm(messages, now=datetime.now(UTC), cooldown=cooldown)
