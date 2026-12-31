"""Request business-owned environment cleanup through the authenticated Backend API."""

from uuid import UUID

import httpx
from pydantic import SecretStr

from worker.jobs.deployments.maintenance import EnvironmentCleanupRequester


class BackendEnvironmentCleanupRequester(EnvironmentCleanupRequester):
    def __init__(self, base_url: str, token: SecretStr) -> None:
        root = base_url.rstrip("/")
        self._cleanup_url = f"{root}/internal/environments"
        self._expire_url = f"{root}/internal/environments/expire"
        self._token = token

    async def request_cleanup(self, *, project_id: UUID, environment_id: UUID) -> None:
        timeout = httpx.Timeout(5.0, connect=2.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                f"{self._cleanup_url}/{project_id}/{environment_id}/cleanup",
                headers=self._headers(),
            )
            response.raise_for_status()

    async def expire(self) -> None:
        timeout = httpx.Timeout(5.0, connect=2.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(self._expire_url, headers=self._headers())
            response.raise_for_status()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token.get_secret_value()}"}


class DisabledEnvironmentCleanupRequester(EnvironmentCleanupRequester):
    async def request_cleanup(self, *, project_id: UUID, environment_id: UUID) -> None:
        raise RuntimeError("Environment cleanup has no authenticated Backend context")

    async def expire(self) -> None:
        return None
