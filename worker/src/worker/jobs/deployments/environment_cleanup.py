"""Request business-owned environment cleanup through the shared outbox."""

from uuid import UUID, uuid4

from ownlayer_contracts.worker_requests import (
    EnvironmentCleanupRequestMessage,
    environment_cleanup_request,
    environment_expiration_request,
)
from worker.jobs.deployments.maintenance import EnvironmentCleanupRequester
from worker.persistence.business_requests import SQLAlchemyWorkerBusinessRequests


class WorkerEnvironmentCleanupRequester(EnvironmentCleanupRequester):
    def __init__(self, requests: SQLAlchemyWorkerBusinessRequests) -> None:
        self._requests = requests

    async def request_cleanup(self, *, project_id: UUID, environment_id: UUID) -> None:
        message = EnvironmentCleanupRequestMessage(
            project_id=project_id,
            environment_id=environment_id,
        )
        await self._requests.publish(environment_cleanup_request(message))

    async def expire(self) -> None:
        await self._requests.publish(environment_expiration_request(uuid4()))
