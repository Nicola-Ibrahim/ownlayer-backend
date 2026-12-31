"""Read hosting SSH credentials from the authenticated Backend context API."""

import httpx
from pydantic import BaseModel, SecretStr

from ownlayer_contracts.hosting import (
    HostingConfigurationPublicationExecutionContext,
    HostingDeliveryConfigurationExecutionContext,
    HostingDisconnectionExecutionContext,
    HostingExecutionContextRequest,
)
from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
)
from worker.errors import WorkerFailure
from worker.jobs.hosting.contracts import (
    HostingExecutionContextReader,
    HostingServerCredentialContextReader,
)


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


class BackendHostingExecutionContextReader(HostingExecutionContextReader):
    def __init__(self, base_url: str, token: SecretStr) -> None:
        root = base_url.rstrip("/")
        self._configuration_url = f"{root}/internal/hosting/configuration-publication/context"
        self._delivery_url = f"{root}/internal/hosting/delivery-configuration/context"
        self._disconnection_url = f"{root}/internal/hosting/disconnection/context"
        self._token = token

    async def load_disconnection(
        self, request: HostingExecutionContextRequest
    ) -> HostingDisconnectionExecutionContext:
        return await self._read(
            self._disconnection_url, request, HostingDisconnectionExecutionContext
        )

    async def load_configuration_publication(
        self, request: HostingExecutionContextRequest
    ) -> HostingConfigurationPublicationExecutionContext:
        return await self._read(
            self._configuration_url, request, HostingConfigurationPublicationExecutionContext
        )

    async def load_delivery_configuration(
        self, request: HostingExecutionContextRequest
    ) -> HostingDeliveryConfigurationExecutionContext:
        return await self._read(
            self._delivery_url, request, HostingDeliveryConfigurationExecutionContext
        )

    async def _read[ContextT: BaseModel](
        self,
        url: str,
        request: HostingExecutionContextRequest,
        model: type[ContextT],
    ) -> ContextT:
        timeout = httpx.Timeout(15.0, connect=2.0)
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                response = await client.post(
                    url,
                    json=request.model_dump(mode="json"),
                    headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
                )
        except httpx.HTTPError as error:
            raise WorkerFailure(
                "hosting_context_unavailable",
                "Backend hosting execution context could not be reached",
                kind="unavailable",
            ) from error
        if response.status_code == 404:
            raise WorkerFailure(
                "hosting_execution_not_found", "Hosting execution is unavailable", kind="conflict"
            )
        if response.status_code == 409:
            raise WorkerFailure(
                "hosting_execution_changed", "Accepted hosting execution changed", kind="conflict"
            )
        try:
            response.raise_for_status()
            return model.model_validate_json(response.content)
        except httpx.HTTPStatusError as error:
            raise WorkerFailure(
                "hosting_context_unavailable",
                "Backend rejected hosting execution context",
                kind="unavailable" if response.status_code >= 500 else "conflict",
            ) from error
        except ValueError as error:
            raise WorkerFailure(
                "hosting_context_invalid",
                "Backend returned invalid hosting execution context",
                kind="conflict",
            ) from error
