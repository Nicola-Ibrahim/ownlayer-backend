"""Schedule durable preview deployments after their build prerequisites are ready."""

from uuid import UUID

from ownlayer_contracts.delivery import PreviewDeploymentScheduleRequest
from ownlayer_contracts.worker_requests import (
    PreviewDeploymentScheduleRequestMessage,
    preview_deployment_schedule_request,
)
from worker.jobs.deployments.contracts import PreviewApplicationDeploymentExecution
from worker.persistence.business_requests import SQLAlchemyWorkerBusinessRequests


class WorkerPreviewApplicationDeploymentExecution(PreviewApplicationDeploymentExecution):
    def __init__(self, requests: SQLAlchemyWorkerBusinessRequests) -> None:
        self._requests = requests

    async def schedule(
        self,
        *,
        project_id: UUID,
        environment_id: UUID,
        build_id: UUID,
    ) -> None:
        request = PreviewDeploymentScheduleRequest(
            project_id=project_id,
            environment_id=environment_id,
            build_id=build_id,
        )
        message = PreviewDeploymentScheduleRequestMessage(request=request)
        await self._requests.publish(preview_deployment_schedule_request(message))


class DeployPreviewJob:
    def __init__(self, execution: PreviewApplicationDeploymentExecution) -> None:
        self._execution = execution

    async def execute(self, *, project_id: UUID, environment_id: UUID, build_id: UUID) -> None:
        await self._execution.schedule(
            project_id=project_id,
            environment_id=environment_id,
            build_id=build_id,
        )
