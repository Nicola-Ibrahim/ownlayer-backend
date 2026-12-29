"""Schedule durable preview deployments after their build prerequisites are ready."""

from datetime import datetime, timedelta
from uuid import UUID

from hub.domain.resources.target import InfrastructureTarget, TargetCapability
from worker.jobs.deployments.contracts import (
    PreviewApplicationDeploymentExecution,
    PreviewApplicationDeploymentScheduled,
)
from worker.jobs.outbox_contracts import OutboxRecovery


class DeployPreviewJob:
    def __init__(
        self, execution: PreviewApplicationDeploymentExecution, target: InfrastructureTarget
    ) -> None:
        self._execution = execution
        self._target = target

    async def execute(
        self, *, project_id: UUID, environment_id: UUID, build_id: UUID
    ) -> PreviewApplicationDeploymentScheduled | None:
        self._target.require(TargetCapability.CONTAINER_DEPLOYMENT)
        return await self._execution.schedule(
            project_id=project_id,
            environment_id=environment_id,
            build_id=build_id,
            target=self._target,
        )


class RecoverPreviewApplicationDeploymentsJob:
    def __init__(
        self, execution: PreviewApplicationDeploymentExecution, recovery: OutboxRecovery
    ) -> None:
        self._execution = execution
        self._recovery = recovery

    async def execute(self, *, now: datetime, cooldown: timedelta, limit: int = 100) -> int:
        messages = await self._execution.recoverable(now=now, limit=limit)
        return await self._recovery.rearm(messages, cooldown=cooldown)
