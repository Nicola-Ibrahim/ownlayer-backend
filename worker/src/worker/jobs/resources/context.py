"""Read an authorized resource execution context from the Backend."""

import httpx

from ownlayer_contracts.resources import ResourceExecutionContext, ResourceExecutionContextRequest
from worker.backend_client import BackendClient
from worker.jobs.resources.contracts import ResourceExecutionContextReader


class BackendResourceExecutionContextReader(ResourceExecutionContextReader):
    def __init__(self, client: BackendClient) -> None:
        self._client = client

    async def get(self, request: ResourceExecutionContextRequest) -> ResourceExecutionContext:
        timeout = httpx.Timeout(5.0, connect=2.0)
        response = await self._client.post(
            "/internal/resource-operations/context", request, timeout=timeout
        )
        response.raise_for_status()
        return ResourceExecutionContext.model_validate_json(response.content)
