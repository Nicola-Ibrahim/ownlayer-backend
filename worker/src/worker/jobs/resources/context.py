"""Read an authorized resource execution context from the Backend."""

import httpx
from pydantic import SecretStr

from ownlayer_contracts.resources import ResourceExecutionContext, ResourceExecutionContextRequest
from worker.jobs.resources.contracts import ResourceExecutionContextReader


class BackendResourceExecutionContextReader(ResourceExecutionContextReader):
    def __init__(self, base_url: str, token: SecretStr) -> None:
        self._url = f"{base_url.rstrip('/')}/internal/resource-operations/context"
        self._token = token

    async def get(self, request: ResourceExecutionContextRequest) -> ResourceExecutionContext:
        timeout = httpx.Timeout(5.0, connect=2.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                self._url,
                json=request.model_dump(mode="json"),
                headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
            )
            response.raise_for_status()
            return ResourceExecutionContext.model_validate_json(response.content)
