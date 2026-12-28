"""Revoke Hub's customer VPS management credential."""

from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.infrastructure.servers.register_server import (
    CustomerVpsResult,
    customer_vps_result,
)
from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerVerificationRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from shared.mediator import AuthorizationMetadata, Command, command_handler


class DisconnectServerCommand(BaseModel, Command[CustomerVpsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.disconnect", resource="customer_vps"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    server_id: UUID


@command_handler(DisconnectServerCommand)
class DisconnectServerHandler:
    def __init__(
        self,
        servers: CustomerVpsRepository,
        verifications: ServerVerificationRepository,
        configurations: ServerConfigurationRepository,
    ) -> None:
        self._servers = servers
        self._verifications = verifications
        self._configurations = configurations

    async def execute(self, command: DisconnectServerCommand) -> CustomerVpsResult:
        active_verification = await self._verifications.get_active_for_update(
            organization_id=command.organization_id,
            server_id=command.server_id,
        )
        active_configuration = await self._configurations.get_active_for_update(
            organization_id=command.organization_id,
            server_id=command.server_id,
        )
        if (
            active_configuration is not None
            and active_configuration.status is ServerConfigurationStatus.RUNNING
        ):
            raise HubApplicationError(
                "server_configuration_in_progress",
                "Wait for server configuration to finish before disconnecting management",
                kind="conflict",
            )
        record = await self._servers.get_for_update(
            organization_id=command.organization_id,
            server_id=command.server_id,
        )
        if record is None:
            raise HubApplicationError("not_found", "Server was not found", kind="not_found")
        server, _, _ = record
        now = datetime.now(UTC)
        if active_verification is not None:
            await self._verifications.save(active_verification.cancel(now=now))
        if active_configuration is not None:
            await self._configurations.save(active_configuration.cancel(now=now))
        disconnected = server.disconnect()
        if disconnected is not server and not await self._servers.disconnect(
            disconnected, expected_version=server.version
        ):
            raise HubApplicationError(
                "server_changed",
                "Server state changed while disconnecting management access",
                kind="conflict",
            )
        return customer_vps_result(disconnected)
