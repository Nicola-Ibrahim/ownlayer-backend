"""Ask Backend to schedule bounded inspections for configured provider targets."""

from uuid import UUID

import httpx

from ownlayer_contracts.resources import (
    ProviderResourceObservation,
    ResourceReconciliationRequest,
)
from worker.backend_client import BackendClient
from worker.jobs.resources.contracts import ComputeProvider, DatabaseProvider


class RequestResourceReconciliationJob:
    def __init__(
        self,
        client: BackendClient,
        installation_id: UUID,
        providers: dict[str, DatabaseProvider | ComputeProvider],
    ) -> None:
        self._client = client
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
        request = ResourceReconciliationRequest(observations=tuple(observations))
        timeout = httpx.Timeout(5.0, connect=2.0)
        response = await self._client.post(
            "/internal/resource-operations/reconcile", request, timeout=timeout
        )
        response.raise_for_status()
