"""Read an accepted build's immutable execution inputs through Backend's private API."""

import httpx
from pydantic import SecretStr

from ownlayer_contracts.delivery import (
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
)
from worker.errors import WorkerFailure
from worker.jobs.builds.contracts import ImageBuildExecutionContextReader


class BackendImageBuildExecutionContextReader(ImageBuildExecutionContextReader):
    def __init__(self, base_url: str, token: SecretStr) -> None:
        self._url = f"{base_url.rstrip('/')}/internal/delivery/builds/context"
        self._token = token

    async def load(self, request: ImageBuildExecutionContextRequest) -> ImageBuildExecutionContext:
        timeout = httpx.Timeout(15.0, connect=2.0)
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                response = await client.post(
                    self._url,
                    json=request.model_dump(mode="json"),
                    headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
                )
        except httpx.HTTPError as error:
            raise WorkerFailure(
                "build_context_unavailable",
                "Backend build context could not be reached",
                kind="unavailable",
            ) from error
        if response.status_code == 404:
            raise WorkerFailure("build_not_found", "Build is unavailable", kind="conflict")
        if response.status_code == 409:
            raise WorkerFailure(
                "build_execution_stale", "Build is no longer current", kind="conflict"
            )
        try:
            response.raise_for_status()
            return ImageBuildExecutionContext.model_validate_json(response.content)
        except httpx.HTTPStatusError as error:
            raise WorkerFailure(
                "build_context_unavailable",
                "Backend rejected build context request",
                kind="unavailable" if response.status_code >= 500 else "conflict",
            ) from error
        except ValueError as error:
            raise WorkerFailure(
                "build_context_invalid",
                "Backend returned an invalid build context",
                kind="conflict",
            ) from error
