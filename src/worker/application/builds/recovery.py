"""Repair durable build and customer-workflow wake-ups."""

from datetime import UTC, datetime, timedelta

from hub.application.messages.delivery import (
    BuildExecutionRequested,
    CustomerBuildCancellationRequested,
)
from hub.domain.delivery.build import BuildExecutionStrategy
from worker.application.interfaces.delivery import BuildExecutionQueue
from worker.application.interfaces.outbox import OutboxRecovery


class RecoverBuildExecutionsHandler:
    def __init__(self, queue: BuildExecutionQueue, outbox: OutboxRecovery) -> None:
        self._queue = queue
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        now = datetime.now(UTC)
        recoverable = await self._queue.recoverable_builds()
        external = await self._queue.recoverable_external_builds()
        cancellations = await self._queue.recoverable_external_cancellations()
        messages = (
            tuple(
                BuildExecutionRequested(build_id, generation, BuildExecutionStrategy.HUB_MANAGED)
                for build_id, generation in recoverable
            )
            + tuple(
                BuildExecutionRequested(
                    build_id, generation, BuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                )
                for build_id, generation in external
            )
            + tuple(
                CustomerBuildCancellationRequested(build_id, generation)
                for build_id, generation in cancellations
            )
        )
        return await self._outbox.rearm(messages, now=now, cooldown=cooldown)
