"""Authorize one Worker request for a short lived server verification context."""

from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, SecretStr

from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerCredentialCipher,
    ServerCredentialCipherError,
    ServerVerificationRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.server_verification_contracts import ServerVerificationContext
from shared.mediator import AuthorizationMetadata, Command, command_handler


class GetServerVerificationContextCommand(BaseModel, Command["ServerVerificationContext"]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.verify.context", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    operation_id: UUID
    generation: int
    expected_server_version: int


@command_handler(GetServerVerificationContextCommand)
class GetServerVerificationContextHandler:
    def __init__(
        self,
        servers: CustomerVpsRepository,
        verifications: ServerVerificationRepository,
        cipher: ServerCredentialCipher | None,
    ) -> None:
        self._servers = servers
        self._verifications = verifications
        self._cipher = cipher

    async def execute(
        self, command: GetServerVerificationContextCommand
    ) -> ServerVerificationContext:
        if self._cipher is None:
            raise HubApplicationError(
                "credentials_unavailable", "Execution is unavailable", kind="unavailable"
            )
        operation = await self._verifications.get_for_update(command.operation_id)
        if (
            operation is None
            or operation.execution_protocol != "v2"
            or operation.dispatch_generation != command.generation
            or operation.expected_server_version != command.expected_server_version
            or operation.status.value not in {"pending", "running"}
            or operation.deadline_at <= datetime.now(UTC)
        ):
            raise HubApplicationError(
                "verification_obsolete", "Execution request is obsolete", kind="conflict"
            )
        record = await self._servers.get_for_update(
            organization_id=operation.organization_id, server_id=operation.server_id
        )
        if record is None:
            raise HubApplicationError(
                "server_unavailable", "Server is unavailable", kind="conflict"
            )
        server, ciphertext, key_id = record
        if (
            server.version != command.expected_server_version
            or ciphertext is None
            or key_id is None
        ):
            raise HubApplicationError(
                "credentials_unavailable", "Server credentials are unavailable", kind="conflict"
            )
        try:
            private_key = self._cipher.decrypt(
                server_id=server.id,
                organization_id=server.organization_id,
                ciphertext=ciphertext,
                key_id=key_id,
            )
        except ServerCredentialCipherError as error:
            raise HubApplicationError(
                "credentials_unavailable", "Server credentials are unavailable", kind="conflict"
            ) from error
        return ServerVerificationContext(
            server_id=server.id,
            organization_id=server.organization_id,
            expected_server_version=server.version,
            hostname=server.hostname,
            port=server.port,
            username=server.username,
            host_key_fingerprint=server.host_key_fingerprint,
            private_key=SecretStr(private_key.value),
        )
