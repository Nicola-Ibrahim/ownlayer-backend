"""Request a Hub-owned resource lease sweep through the shared outbox."""

from uuid import uuid4

from ownlayer_contracts.worker_requests import resource_lease_expiration_request
from worker.persistence.business_requests import SQLAlchemyWorkerBusinessRequests


class ExpireResourceLeasesJob:
    def __init__(self, requests: SQLAlchemyWorkerBusinessRequests) -> None:
        self._requests = requests

    async def execute(self) -> None:
        await self._requests.publish(resource_lease_expiration_request(uuid4()))
