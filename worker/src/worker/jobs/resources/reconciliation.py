"""Publish bounded provider observations for Hub-owned reconciliation."""

from uuid import UUID, uuid4

from ownlayer_contracts.resources import (
    ProviderResourceObservation,
    ResourceReconciliationRequest,
)
from ownlayer_contracts.worker_requests import (
    ResourceReconciliationRequestMessage,
    resource_reconciliation_request,
)
from worker.jobs.resources.contracts import ComputeProvider, DatabaseProvider
from worker.persistence.business_requests import SQLAlchemyWorkerBusinessRequests


class RequestResourceReconciliationJob:
    def __init__(
        self,
        requests: SQLAlchemyWorkerBusinessRequests,
        installation_id: UUID,
        providers: dict[str, DatabaseProvider | ComputeProvider],
    ) -> None:
        self._requests = requests
        self._installation_id = installation_id
        self._providers = providers

    async def execute(self) -> None:
        observations = []
        for target_id, provider in sorted(self._providers.items()):
            resource_ids = await provider.discover(self._installation_id)
            observations.append(
                ProviderResourceObservation(
                    target_id=target_id,
                    resource_ids=tuple(sorted(resource_ids)),
                )
            )
        request = ResourceReconciliationRequestMessage(
            request_id=uuid4(),
            request=ResourceReconciliationRequest(observations=tuple(observations)),
        )
        await self._requests.publish(resource_reconciliation_request(request))
