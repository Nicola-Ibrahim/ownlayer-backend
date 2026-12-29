"""Request durable verification of an organization-owned VPS."""

from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerCredentialCipher,
    ServerVerificationRepository,
)
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.shared.errors import HubApplicationError
from hub.domain.infrastructure.server_verification import (
    ServerVerificationOperation,
    ServerVerificationStatus,
)
from hub.messages.infrastructure import verify_customer_server_v2
from shared.mediator import AuthorizationMetadata, Command, command_handler


class ServerVerificationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    operation_id: UUID
    organization_id: UUID
    server_id: UUID
    status: ServerVerificationStatus
    attempts: int
    created_at: datetime
    completed_at: datetime | None
    error_code: str | None


class RequestServerVerificationCommand(BaseModel, Command[ServerVerificationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.verify", resource="customer_vps"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    server_id: UUID


@command_handler(RequestServerVerificationCommand)
class RequestServerVerificationHandler:
    def __init__(
        self,
        servers: CustomerVpsRepository,
        verifications: ServerVerificationRepository,
        outbox: TransactionalOutbox,
        server_cipher: ServerCredentialCipher | None,
        server_verification_execution_enabled: bool,
    ) -> None:
        self._servers = servers
        self._verifications = verifications
        self._outbox = outbox
        self._server_cipher = server_cipher
        self._server_verification_execution_enabled = server_verification_execution_enabled

    async def execute(self, command: RequestServerVerificationCommand) -> ServerVerificationResult:
        if self._server_cipher is None or not self._server_verification_execution_enabled:
            raise HubApplicationError(
                "server_execution_disabled",
                "Customer server execution is not enabled",
                kind="unavailable",
            )
        server = await self._servers.get(
            organization_id=command.organization_id,
            server_id=command.server_id,
        )
        if server is None:
            raise HubApplicationError("not_found", "Server was not found", kind="not_found")
        record = await self._servers.get_for_update(
            organization_id=command.organization_id,
            server_id=command.server_id,
        )
        if record is None:
            raise HubApplicationError("not_found", "Server was not found", kind="not_found")
        server, ciphertext, key_id = record
        if ciphertext is None or key_id is None:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "Customer server management credentials are disconnected",
                kind="conflict",
            )
        current = await self._verifications.get_active(
            organization_id=server.organization_id,
            server_id=server.id,
        )
        if current is not None:
            return ServerVerificationResult(
                operation_id=current.id,
                organization_id=current.organization_id,
                server_id=current.server_id,
                status=current.status,
                attempts=current.attempts,
                created_at=current.created_at,
                completed_at=current.completed_at,
                error_code=current.error_code,
            )
        now = datetime.now(UTC)
        operation = ServerVerificationOperation.request(
            operation_id=uuid4(),
            organization_id=server.organization_id,
            server_id=server.id,
            expected_server_version=server.version,
            now=now,
            execution_protocol="v2",
        )
        if not await self._verifications.add(operation):
            existing = await self._verifications.get_active(
                organization_id=server.organization_id,
                server_id=server.id,
            )
            if existing is None:
                raise HubApplicationError(
                    "verification_conflict",
                    "Server verification could not be scheduled",
                    kind="conflict",
                )
            return ServerVerificationResult(
                operation_id=existing.id,
                organization_id=existing.organization_id,
                server_id=existing.server_id,
                status=existing.status,
                attempts=existing.attempts,
                created_at=existing.created_at,
                completed_at=existing.completed_at,
                error_code=existing.error_code,
            )
        await self._outbox.schedule(
            verify_customer_server_v2(
                operation.id,
                operation.dispatch_generation,
                operation.expected_server_version,
                operation.deadline_at,
            ),
            available_at=operation.next_attempt_at,
        )
        return ServerVerificationResult(
            operation_id=operation.id,
            organization_id=operation.organization_id,
            server_id=operation.server_id,
            status=operation.status,
            attempts=operation.attempts,
            created_at=operation.created_at,
            completed_at=operation.completed_at,
            error_code=operation.error_code,
        )
