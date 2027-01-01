"""Pooled authenticated transport for Worker calls to Backend's private API."""

import httpx
from pydantic import BaseModel, SecretStr


class BackendClient:
    def __init__(
        self,
        base_url: str,
        token: SecretStr,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=f"{base_url.rstrip('/')}/",
            headers={"Authorization": f"Bearer {token.get_secret_value()}"},
            timeout=httpx.Timeout(15.0, connect=2.0),
            trust_env=False,
            transport=transport,
        )

    async def post(
        self,
        path: str,
        request: BaseModel | None = None,
        *,
        timeout: httpx.Timeout | None = None,
    ) -> httpx.Response:
        payload = None if request is None else request.model_dump(mode="json")
        return await self._http.post(path.lstrip("/"), json=payload, timeout=timeout)

    async def aclose(self) -> None:
        await self._http.aclose()
