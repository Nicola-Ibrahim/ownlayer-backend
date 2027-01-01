"""Request business-owned environment cleanup through the authenticated Backend API."""

from uuid import UUID

import httpx

from worker.backend_client import BackendClient
from worker.jobs.deployments.maintenance import EnvironmentCleanupRequester


class BackendEnvironmentCleanupRequester(EnvironmentCleanupRequester):
    def __init__(self, client: BackendClient) -> None:
        self._client = client

    async def request_cleanup(self, *, project_id: UUID, environment_id: UUID) -> None:
        response = await self._client.post(
            f"/internal/environments/{project_id}/{environment_id}/cleanup",
            timeout=httpx.Timeout(5.0, connect=2.0),
        )
        response.raise_for_status()

    async def expire(self) -> None:
        response = await self._client.post(
            "/internal/environments/expire", timeout=httpx.Timeout(5.0, connect=2.0)
        )
        response.raise_for_status()


class DisabledEnvironmentCleanupRequester(EnvironmentCleanupRequester):
    async def request_cleanup(self, *, project_id: UUID, environment_id: UUID) -> None:
        raise RuntimeError("Environment cleanup has no authenticated Backend context")

    async def expire(self) -> None:
        return None
