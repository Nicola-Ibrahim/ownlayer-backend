"""Register a customer-owned Linux VPS and encrypt its management key."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from hub.application.interfaces.infrastructure import (
    MAX_SSH_PRIVATE_KEY_LENGTH,
    CustomerVpsRepository,
    ServerCredentialCipher,
    ServerCredentialCipherError,
    SshPrivateKey,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.infrastructure.server import CustomerServerStatus, CustomerVps
from shared.mediator import AuthorizationMetadata, Command, command_handler


class ServerInspectionResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    address: str
    operating_system: str
    distribution: str
    os_version: str
    architecture: str
    cpu_count: int
    memory_bytes: int
    available_storage_bytes: int
    docker_version: str | None


class CustomerVpsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    server_id: UUID
    organization_id: UUID
    name: str
    hostname: str
    port: int
    username: str
    host_key_fingerprint: str
    status: CustomerServerStatus
    version: int
    created_at: datetime
    verified_at: datetime | None
    inspection: ServerInspectionResult | None


class RegisterServerCommand(BaseModel, Command[CustomerVpsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.register", resource="customer_vps"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    name: str = Field(min_length=1, max_length=100)
    hostname: str = Field(min_length=1, max_length=253)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=32)
    host_key_fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")
    private_key: SecretStr = Field(max_length=MAX_SSH_PRIVATE_KEY_LENGTH, repr=False)


@command_handler(RegisterServerCommand)
class RegisterServerHandler:
    def __init__(
        self, servers: CustomerVpsRepository, cipher: ServerCredentialCipher | None
    ) -> None:
        self._servers = servers
        self._cipher = cipher

    async def execute(self, command: RegisterServerCommand) -> CustomerVpsResult:
        if self._cipher is None:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "Customer server management is not configured",
                kind="unavailable",
            )
        now = await self._servers.current_time()
        server = CustomerVps.register(
            server_id=uuid4(),
            organization_id=command.organization_id,
            name=command.name,
            hostname=command.hostname,
            port=command.port,
            username=command.username,
            host_key_fingerprint=command.host_key_fingerprint,
            now=now,
        )
        private_key = SshPrivateKey(command.private_key.get_secret_value())
        try:
            ciphertext = self._cipher.encrypt(
                server_id=server.id,
                organization_id=server.organization_id,
                private_key=private_key,
            )
        except ServerCredentialCipherError as error:
            raise HubApplicationError(
                "server_credentials_unavailable",
                "Customer server credentials could not be protected",
                kind="unavailable",
            ) from error
        if not await self._servers.add(
            server,
            credential_ciphertext=ciphertext,
            credential_key_id=self._cipher.key_id,
        ):
            raise HubApplicationError(
                "server_name_conflict",
                "A server with this name already exists in the organization",
                kind="conflict",
            )
        return customer_vps_result(server)


def customer_vps_result(server: CustomerVps) -> CustomerVpsResult:
    inspection = server.inspection
    return CustomerVpsResult(
        server_id=server.id,
        organization_id=server.organization_id,
        name=server.name,
        hostname=server.hostname,
        port=server.port,
        username=server.username,
        host_key_fingerprint=server.host_key_fingerprint,
        status=server.status,
        version=server.version,
        created_at=server.created_at,
        verified_at=server.verified_at,
        inspection=(
            None
            if inspection is None
            else ServerInspectionResult(
                address=inspection.address,
                operating_system=inspection.operating_system,
                distribution=inspection.distribution,
                os_version=inspection.os_version,
                architecture=inspection.architecture,
                cpu_count=inspection.cpu_count,
                memory_bytes=inspection.memory_bytes,
                available_storage_bytes=inspection.available_storage_bytes,
                docker_version=inspection.docker_version,
            )
        ),
    )
