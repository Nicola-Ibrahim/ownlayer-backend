"""Read hosting SSH credentials from the authenticated Backend context API."""

import httpx
from pydantic import SecretStr

from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
)
from worker.errors import WorkerFailure
from worker.jobs.hosting.contracts import HostingServerCredentialContextReader


class BackendHostingServerCredentialContextReader(HostingServerCredentialContextReader):
    def __init__(self, base_url: str, token: SecretStr) -> None:
        self._url = f"{base_url.rstrip('/')}/internal/hosting-deliveries/server-credential-context"
        self._token = token

    async def get(
        self, request: HostingServerCredentialContextRequest
    ) -> HostingServerCredentialContext:
        timeout = httpx.Timeout(5.0, connect=2.0)
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                response = await client.post(
                    self._url,
                    json=request.model_dump(mode="json"),
                    headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
                )
                response.raise_for_status()
                return HostingServerCredentialContext.model_validate_json(response.content)
        except httpx.HTTPStatusError as error:
            if error.response.status_code >= 500:
                raise WorkerFailure(
                    "hosting_context_unavailable",
                    "Hosting server context is temporarily unavailable",
                    kind="unavailable",
                ) from error
            raise WorkerFailure(
                "hosting_context_rejected",
                "Hosting server context is unavailable",
                kind="conflict",
            ) from error
        except (httpx.HTTPError, TimeoutError) as error:
            raise WorkerFailure(
                "hosting_context_unavailable",
                "Hosting server context is temporarily unavailable",
                kind="unavailable",
            ) from error
