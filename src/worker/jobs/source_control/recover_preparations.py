"""Repair durable repository source preparation wake-ups."""

from datetime import UTC, datetime, timedelta

from hub.application.messages.source_control import (
    SourcePreparationRequested,
)
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import SourcePreparationExecutionQueue


class RecoverSourcePreparationsJob:
    def __init__(self, queue: SourcePreparationExecutionQueue, outbox: OutboxRecovery) -> None:
        self._queue = queue
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        recoverable = await self._queue.recoverable()
        messages = tuple(
            SourcePreparationRequested(preparation_id, generation)
            for preparation_id, generation in recoverable
        )
        return await self._outbox.rearm(messages, now=datetime.now(UTC), cooldown=cooldown)
