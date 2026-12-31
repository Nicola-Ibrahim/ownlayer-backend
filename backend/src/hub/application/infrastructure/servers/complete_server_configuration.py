"""Apply a fenced server configuration result from the Worker."""

from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.infrastructure.server import CustomerServerStatus
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from ownlayer_contracts.infrastructure import ServerConfigurationResultMessage


class CompleteServerConfigurationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    applied: bool
    duplicate: bool


class CompleteServerConfigurationCommand(BaseModel, Command[CompleteServerConfigurationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.configure.result", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    message: ServerConfigurationResultMessage


@command_handler(CompleteServerConfigurationCommand)
class CompleteServerConfigurationHandler:
    def __init__(
        self,
        servers: CustomerVpsRepository,
        configurations: ServerConfigurationRepository,
    ) -> None:
        self._servers = servers
        self._configurations = configurations

    async def execute(
        self, command: CompleteServerConfigurationCommand
    ) -> CompleteServerConfigurationResult:
        message = command.message
        operation = await self._configurations.get_for_update(message.operation_id)
        if (
            operation is None
            or operation.dispatch_generation != message.generation
            or operation.expected_server_version != message.expected_server_version
        ):
            return CompleteServerConfigurationResult(applied=False, duplicate=False)
        if operation.status in {
            ServerConfigurationStatus.SUCCEEDED,
            ServerConfigurationStatus.FAILED,
            ServerConfigurationStatus.CANCELLED,
        }:
            return CompleteServerConfigurationResult(
                applied=False,
                duplicate=(
                    operation.status.value == message.outcome
                    and operation.attempts == message.attempt
                    and operation.error_code == message.error_code
                ),
            )
        if message.attempt < operation.attempts:
            return CompleteServerConfigurationResult(applied=False, duplicate=False)
        now = datetime.now(UTC)
        if message.occurred_at < operation.created_at:
            raise HubApplicationError(
                "configuration_result_invalid",
                "Server configuration result timestamp is invalid",
                kind="invalid",
            )
        if message.occurred_at > operation.deadline_at:
            return CompleteServerConfigurationResult(applied=False, duplicate=False)
        if (message.occurred_at - now).total_seconds() > 120:
            raise HubApplicationError(
                "configuration_result_invalid",
                "Server configuration result timestamp is invalid",
                kind="invalid",
            )
        record = await self._servers.get_for_update(
            organization_id=operation.organization_id, server_id=operation.server_id
        )
        if record is None:
            return CompleteServerConfigurationResult(applied=False, duplicate=False)
        server, _ciphertext, _key_id = record
        if (
            server.version != message.expected_server_version
            or server.status is not CustomerServerStatus.VERIFIED
        ):
            return CompleteServerConfigurationResult(applied=False, duplicate=False)
        try:
            updated = operation.apply_worker_result(
                generation=message.generation,
                expected_server_version=message.expected_server_version,
                attempt=message.attempt,
                outcome=message.outcome,
                error_code=message.error_code,
                now=now,
            )
        except DomainError as error:
            raise HubApplicationError(
                "configuration_result_invalid",
                "Server configuration result is invalid",
                kind="conflict",
            ) from error
        if updated == operation:
            return CompleteServerConfigurationResult(applied=False, duplicate=True)
        await self._configurations.save(updated)
        return CompleteServerConfigurationResult(applied=True, duplicate=False)
