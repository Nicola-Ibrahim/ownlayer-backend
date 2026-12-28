"""Repair durable deployment and customer-workflow wake-ups."""

from datetime import UTC, datetime, timedelta

from hub.application.messages.delivery import DeploymentExecutionRequested
from hub.domain.delivery.deployment import DeploymentExecutionStrategy
from worker.application.interfaces.delivery import DeploymentExecutionQueue
from worker.application.interfaces.outbox import OutboxRecovery


class RecoverDeploymentExecutionsHandler:
    def __init__(self, queue: DeploymentExecutionQueue, outbox: OutboxRecovery) -> None:
        self._queue = queue
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        now = datetime.now(UTC)
        recoverable = await self._queue.recoverable_deployments()
        external = await self._queue.recoverable_external_deployments()
        messages = tuple(
            DeploymentExecutionRequested(
                deployment_id, generation, DeploymentExecutionStrategy.HUB_MANAGED
            )
            for deployment_id, generation in recoverable
        ) + tuple(
            DeploymentExecutionRequested(
                deployment_id, generation, DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            )
            for deployment_id, generation in external
        )
        return await self._outbox.rearm(messages, now=now, cooldown=cooldown)
