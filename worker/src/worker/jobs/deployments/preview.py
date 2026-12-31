"""Schedule durable preview deployments after their build prerequisites are ready."""

from uuid import UUID

from ownlayer_contracts.delivery import PreviewDeploymentScheduleResult
from worker.jobs.deployments.contracts import PreviewApplicationDeploymentExecution


class DeployPreviewJob:
    def __init__(self, execution: PreviewApplicationDeploymentExecution) -> None:
        self._execution = execution

    async def execute(
        self, *, project_id: UUID, environment_id: UUID, build_id: UUID
    ) -> PreviewDeploymentScheduleResult:
        return await self._execution.schedule(
            project_id=project_id,
            environment_id=environment_id,
            build_id=build_id,
        )
