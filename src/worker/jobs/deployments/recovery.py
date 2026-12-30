"""Repair durable deployment and customer-workflow wake-ups."""

from datetime import timedelta

from ownlayer_contracts.delivery import (
    application_deploy,
    workflow_application_deploy,
)
from worker.jobs.deployments.contracts import ApplicationDeploymentExecutionRepository
from worker.jobs.outbox_contracts import OutboxRecovery


class RecoverApplicationDeploymentExecutionsJob:
    def __init__(
        self, repository: ApplicationDeploymentExecutionRepository, outbox: OutboxRecovery
    ) -> None:
        self._repository = repository
        self._outbox = outbox

    async def execute(self, *, cooldown: timedelta) -> int:
        recoverable = await self._repository.recoverable_deployments()
        external = await self._repository.recoverable_external_deployments()
        messages = tuple(
            application_deploy(deployment_id, generation)
            for deployment_id, generation in recoverable
        ) + tuple(
            workflow_application_deploy(deployment_id, generation)
            for deployment_id, generation in external
        )
        return await self._outbox.rearm(messages, cooldown=cooldown)
