"""Ask the Backend to durably enqueue deletion for expired resource leases."""

import httpx

from worker.backend_client import BackendClient


class ExpireResourceLeasesJob:
    def __init__(self, client: BackendClient) -> None:
        self._client = client

    async def execute(self) -> None:
        timeout = httpx.Timeout(5.0, connect=2.0)
        response = await self._client.post("/internal/resource-leases/expire", timeout=timeout)
        response.raise_for_status()
