"""Ask Backend to schedule bounded inspections for configured provider targets."""

from uuid import UUID

import httpx
from pydantic import SecretStr

from ownlayer_contracts.resources import (
    ProviderResourceObservation,
    ResourceReconciliationRequest,
)
from worker.jobs.resources.contracts import ComputeProvider, DatabaseProvider


class RequestResourceReconciliationJob:
    def __init__(
        self,
        base_url: str,
        token: SecretStr,
        installation_id: UUID,
        providers: dict[str, DatabaseProvider | ComputeProvider],
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/internal/resource-operations/reconcile"
        self._token = token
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
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                self._url,
                json=request.model_dump(mode="json"),
                headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
            )
            response.raise_for_status()
