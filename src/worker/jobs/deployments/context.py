"""Read deployment database credentials from an authenticated Backend context."""

import httpx
from pydantic import SecretStr

from ownlayer_contracts.resources import DatabaseRuntimeContext, DatabaseRuntimeContextRequest
from worker.jobs.deployments.contracts import DeploymentDatabaseContextReader


class BackendDeploymentDatabaseContextReader(DeploymentDatabaseContextReader):
    def __init__(self, base_url: str, token: SecretStr) -> None:
        self._url = f"{base_url.rstrip('/')}/internal/deployments/database-context"
        self._token = token

    async def get(self, request: DatabaseRuntimeContextRequest) -> DatabaseRuntimeContext:
        timeout = httpx.Timeout(5.0, connect=2.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                self._url,
                json=request.model_dump(mode="json"),
                headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
            )
            response.raise_for_status()
            return DatabaseRuntimeContext.model_validate_json(response.content)
