"""Rearm durable hosting mutations whose worker was interrupted."""

from datetime import timedelta

from worker.jobs.outbox_contracts import OutboxRecovery


class RecoverHostingMutationsJob:
    def __init__(self, recovery: OutboxRecovery) -> None:
        self._recovery = recovery

    async def execute(self, *, cooldown: timedelta) -> int:
        return await self._recovery.recover_hosting_mutations(cooldown=cooldown)
