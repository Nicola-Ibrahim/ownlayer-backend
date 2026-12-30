"""Repair durable repository source preparation wake-ups."""

from datetime import timedelta

from ownlayer_contracts.source_control import (
    prepare_source,
)
from worker.jobs.outbox_contracts import OutboxRecovery
from worker.jobs.source_control.contracts import SourcePreparationExecutionRepository


class RecoverSourcePreparationsJob:
    def __init__(
        self, repository: SourcePreparationExecutionRepository, outbox: OutboxRecovery
    ) -> None:
        self._repository = repository
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        recoverable = await self._repository.recoverable()
        messages = tuple(
            prepare_source(preparation_id, generation) for preparation_id, generation in recoverable
        )
        return await self._outbox.rearm(messages, cooldown=cooldown)
