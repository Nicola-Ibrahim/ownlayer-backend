"""Request installation of the approved Docker Compose runtime on a verified VPS."""

from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerCredentialCipher,
    ServerCredentialCipherError,
    SshDeploymentKeyGenerator,
)
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.shared.errors import HubApplicationError
from hub.domain.infrastructure.server import CustomerServerStatus
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationOperation,
    ServerConfigurationStatus,
)
from ownlayer_contracts.infrastructure import (
    configure_customer_server,
)


class ServerConfigurationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    operation_id: UUID
    organization_id: UUID
    server_id: UUID
    status: ServerConfigurationStatus
    attempts: int
    created_at: datetime
    completed_at: datetime | None
    error_code: str | None


class RequestServerConfigurationCommand(BaseModel, Command[ServerConfigurationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.configure", resource="customer_vps"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    server_id: UUID


@command_handler(RequestServerConfigurationCommand)
class RequestServerConfigurationHandler:
    def __init__(
        self,
        servers: CustomerVpsRepository,
        configurations: ServerConfigurationRepository,
        outbox: TransactionalOutbox,
        server_cipher: ServerCredentialCipher | None,
        deployment_key_generator: SshDeploymentKeyGenerator,
    ) -> None:
        self._servers = servers
        self._configurations = configurations
        self._outbox = outbox
        self._server_cipher = server_cipher
        self._deployment_key_generator = deployment_key_generator

    async def execute(
        self, command: RequestServerConfigurationCommand
    ) -> ServerConfigurationResult:
        if self._server_cipher is None:
            raise HubApplicationError(
                "server_execution_disabled",
                "Customer server execution is not enabled",
                kind="unavailable",
            )
        record = await self._servers.get_for_update(
            organization_id=command.organization_id,
            server_id=command.server_id,
        )
        if record is None:
            raise HubApplicationError("not_found", "Server was not found", kind="not_found")
        server, ciphertext, key_id = record
        if server.status is not CustomerServerStatus.VERIFIED:
            raise HubApplicationError(
                "server_not_verified",
                "Verify the server before configuring its runtime",
                kind="conflict",
            )
        if ciphertext is None or key_id is None:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "Customer server management credentials are disconnected",
                kind="conflict",
            )
        active = await self._configurations.get_active(
            organization_id=server.organization_id,
            server_id=server.id,
        )
        if active is not None:
            return server_configuration_result(active)
        latest = await self._configurations.get_latest(
            organization_id=server.organization_id,
            server_id=server.id,
        )
        if latest is not None and latest.status is ServerConfigurationStatus.SUCCEEDED:
            return server_configuration_result(latest)
        now = datetime.now(UTC)
        key_pair = self._deployment_key_generator.generate()
        try:
            deployment_ciphertext = self._server_cipher.encrypt(
                server_id=server.id,
                organization_id=server.organization_id,
                private_key=key_pair.private_key,
            )
        except ServerCredentialCipherError as error:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "Deployment credential could not be protected",
                kind="unavailable",
            ) from error
        credential_rotated_server = server.rotate_deployment_credential()
        if not await self._servers.save_deployment_credential(
            credential_rotated_server,
            ciphertext=deployment_ciphertext,
            key_id=self._server_cipher.key_id,
            expected_version=server.version,
        ):
            raise HubApplicationError(
                "server_changed",
                "Server state changed while preparing deployment access",
                kind="conflict",
            )
        operation = ServerConfigurationOperation.request(
            operation_id=uuid4(),
            organization_id=server.organization_id,
            server_id=server.id,
            expected_server_version=credential_rotated_server.version,
            now=now,
            deployment_public_key=key_pair.public_key,
        )
        if not await self._configurations.add(operation):
            active = await self._configurations.get_active(
                organization_id=server.organization_id,
                server_id=server.id,
            )
            if active is None:
                raise HubApplicationError(
                    "configuration_conflict",
                    "Server configuration could not be scheduled",
                    kind="conflict",
                )
            return server_configuration_result(active)
        await self._outbox.schedule(
            configure_customer_server(
                operation.id,
                operation.dispatch_generation,
                operation.expected_server_version,
                operation.deadline_at,
            ),
            available_at=operation.next_attempt_at,
        )
        return server_configuration_result(operation)


def server_configuration_result(
    operation: ServerConfigurationOperation,
) -> ServerConfigurationResult:
    return ServerConfigurationResult(
        operation_id=operation.id,
        organization_id=operation.organization_id,
        server_id=operation.server_id,
        status=operation.status,
        attempts=operation.attempts,
        created_at=operation.created_at,
        completed_at=operation.completed_at,
        error_code=operation.error_code,
    )
