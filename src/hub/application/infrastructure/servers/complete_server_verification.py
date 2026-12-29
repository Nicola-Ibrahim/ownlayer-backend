"""Apply an independently executed server verification result."""

from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerVerificationRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.infrastructure.server import VpsInspection
from hub.domain.infrastructure.server_verification import ServerVerificationStatus
from hub.messages.infrastructure import ServerVerificationResultMessage
from shared.mediator import AuthorizationMetadata, Command, command_handler


class CompleteServerVerificationCommand(BaseModel, Command["CompleteServerVerificationResult"]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.verify.result", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    message: ServerVerificationResultMessage


class CompleteServerVerificationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    applied: bool
    duplicate: bool


@command_handler(CompleteServerVerificationCommand)
class CompleteServerVerificationHandler:
    def __init__(
        self,
        servers: CustomerVpsRepository,
        verifications: ServerVerificationRepository,
    ) -> None:
        self._servers = servers
        self._verifications = verifications

    async def execute(
        self, command: CompleteServerVerificationCommand
    ) -> CompleteServerVerificationResult:
        message = command.message
        operation = await self._verifications.get_for_update(message.operation_id)
        if (
            operation is None
            or operation.execution_protocol != "v2"
            or operation.dispatch_generation != message.generation
            or operation.expected_server_version != message.expected_server_version
        ):
            return CompleteServerVerificationResult(applied=False, duplicate=False)
        if message.attempt < operation.attempts:
            return CompleteServerVerificationResult(applied=False, duplicate=False)
        if operation.status in {
            ServerVerificationStatus.CANCELLED,
            ServerVerificationStatus.SUCCEEDED,
            ServerVerificationStatus.FAILED,
        }:
            return CompleteServerVerificationResult(
                applied=False,
                duplicate=(
                    operation.status.value == message.outcome.value
                    and operation.attempts == message.attempt
                    and operation.error_code == message.error_code
                ),
            )
        record = await self._servers.get_for_update(
            organization_id=operation.organization_id, server_id=operation.server_id
        )
        if record is None:
            return CompleteServerVerificationResult(applied=False, duplicate=False)
        server, _ciphertext, _key_id = record
        if server.version != message.expected_server_version:
            return CompleteServerVerificationResult(applied=False, duplicate=False)
        now = datetime.now(UTC)
        if message.outcome.value == "succeeded":
            if message.observations is None:
                raise HubApplicationError(
                    "verification_result_invalid", "Verification result is invalid", kind="conflict"
                )
            inspection = VpsInspection(
                address=message.observations.address,
                operating_system=message.observations.operating_system,
                distribution=message.observations.distribution,
                os_version=message.observations.os_version,
                architecture=message.observations.architecture,
                cpu_count=message.observations.cpu_count,
                memory_bytes=message.observations.memory_bytes,
                available_storage_bytes=message.observations.available_storage_bytes,
                docker_version=message.observations.docker_version,
            )
            server = server.confirm_verification(inspection=inspection, now=now)
            if not await self._servers.save(
                server, expected_version=message.expected_server_version
            ):
                return CompleteServerVerificationResult(applied=False, duplicate=False)
        updated = operation.apply_worker_result(
            outcome=message.outcome.value,
            attempt=message.attempt,
            now=now,
            error_code=message.error_code,
        )
        await self._verifications.save(updated)
        return CompleteServerVerificationResult(applied=True, duplicate=updated is operation)
