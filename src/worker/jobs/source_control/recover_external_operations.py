"""Repair durable repository source preparation wake-ups."""

from datetime import timedelta

from worker.jobs.outbox_contracts import OutboxRecovery


class RecoverExternalSourceOperationsJob:
    """Rearm accepted operations whose worker was interrupted after publication."""

    def __init__(self, recovery: OutboxRecovery) -> None:
        self._recovery = recovery

    async def execute(self, *, cooldown: timedelta = timedelta(seconds=30)) -> int:
        return await self._recovery.recover_external_source_operations(cooldown=cooldown)
