"""Repair durable deployment and customer-workflow wake-ups."""

from datetime import timedelta

from hub.messages.delivery import application_deploy, workflow_application_deploy
from worker.jobs.deployments.contracts import ApplicationDeploymentExecutionQueue
from worker.jobs.outbox_contracts import OutboxRecovery


class RecoverApplicationDeploymentExecutionsJob:
    def __init__(self, queue: ApplicationDeploymentExecutionQueue, outbox: OutboxRecovery) -> None:
        self._queue = queue
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        recoverable = await self._queue.recoverable_deployments()
        external = await self._queue.recoverable_external_deployments()
        messages = tuple(
            application_deploy(deployment_id, generation)
            for deployment_id, generation in recoverable
        ) + tuple(
            workflow_application_deploy(deployment_id, generation)
            for deployment_id, generation in external
        )
        return await self._outbox.rearm(messages, cooldown=cooldown)
