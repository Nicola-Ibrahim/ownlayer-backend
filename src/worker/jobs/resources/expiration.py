"""Ask the Backend to durably enqueue deletion for expired resource leases."""

import httpx
from pydantic import SecretStr


class ExpireResourceLeasesJob:
    def __init__(self, base_url: str, token: SecretStr) -> None:
        self._url = f"{base_url.rstrip('/')}/internal/resource-leases/expire"
        self._token = token

    async def execute(self) -> None:
        timeout = httpx.Timeout(5.0, connect=2.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                self._url,
                headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
            )
            response.raise_for_status()
