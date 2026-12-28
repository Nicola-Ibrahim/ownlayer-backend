"""Customer-owned infrastructure persistence, credentials, and verification ports."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from hub.domain.errors import DomainError
from hub.domain.infrastructure.aws_connection import (
    AwsCustomerConnection,
)
from hub.domain.infrastructure.server import CustomerVps, VpsInspection
from hub.domain.infrastructure.server_configuration import ServerConfigurationOperation
from hub.domain.infrastructure.server_verification import ServerVerificationOperation
from hub.domain.infrastructure.terraform_run import (
    TerraformRun,
)
from hub.domain.infrastructure.terraform_stack import (
    TerraformStack,
)

MAX_SSH_PRIVATE_KEY_LENGTH = 16_384

if TYPE_CHECKING:
    from identity.contracts import AuthenticatedPrincipal
    from shared.mediator import Command, Query


@dataclass(frozen=True, slots=True)
class SshPrivateKey:
    value: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.value, str)
            or not self.value.startswith("-----BEGIN ")
            or len(self.value) > MAX_SSH_PRIVATE_KEY_LENGTH
        ):
            raise DomainError("SSH private key is invalid.")


class ServerCredentialCipherError(Exception):
    """Credential could not be encrypted or resolved using the configured key."""


class ServerCredentialCipher(ABC):
    @property
    @abstractmethod
    def key_id(self) -> str: ...

    @abstractmethod
    def encrypt(
        self, *, server_id: UUID, organization_id: UUID, private_key: SshPrivateKey
    ) -> bytes: ...

    @abstractmethod
    def decrypt(
        self,
        *,
        server_id: UUID,
        organization_id: UUID,
        ciphertext: bytes,
        key_id: str,
    ) -> SshPrivateKey: ...


@dataclass(frozen=True, slots=True)
class SshDeploymentKeyPair:
    private_key: SshPrivateKey
    public_key: str


class SshDeploymentKeyGenerator(ABC):
    @abstractmethod
    def generate(self) -> SshDeploymentKeyPair: ...


class CustomerVpsRepository(ABC):
    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def add(
        self,
        server: CustomerVps,
        *,
        credential_ciphertext: bytes,
        credential_key_id: str,
    ) -> bool: ...

    @abstractmethod
    async def get(self, *, organization_id: UUID, server_id: UUID) -> CustomerVps | None: ...

    @abstractmethod
    async def get_for_update(
        self, *, organization_id: UUID, server_id: UUID
    ) -> tuple[CustomerVps, bytes | None, str | None] | None: ...

    @abstractmethod
    async def list(
        self, *, organization_id: UUID, after: UUID | None, limit: int
    ) -> tuple[CustomerVps, ...]: ...

    @abstractmethod
    async def save(self, server: CustomerVps, *, expected_version: int) -> bool: ...

    @abstractmethod
    async def disconnect(self, server: CustomerVps, *, expected_version: int) -> bool: ...

    @abstractmethod
    async def save_deployment_credential(
        self,
        server: CustomerVps,
        *,
        ciphertext: bytes,
        key_id: str,
        expected_version: int,
    ) -> bool: ...

    @abstractmethod
    async def get_deployment_credential(
        self, *, organization_id: UUID, server_id: UUID
    ) -> tuple[bytes | None, str | None]: ...


class VpsVerificationProvider(ABC):
    @abstractmethod
    async def verify(self, server: CustomerVps, private_key: SshPrivateKey) -> VpsInspection: ...


class VpsVerificationError(Exception):
    """Safe provider failure without remote output or credential material."""


class ServerVerificationRepository(ABC):
    @abstractmethod
    async def add(self, operation: ServerVerificationOperation) -> bool: ...

    @abstractmethod
    async def get_active(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerVerificationOperation | None: ...

    @abstractmethod
    async def get_active_for_update(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerVerificationOperation | None: ...

    @abstractmethod
    async def get_latest(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerVerificationOperation | None: ...

    @abstractmethod
    async def get_by_id(
        self, *, organization_id: UUID, server_id: UUID, operation_id: UUID
    ) -> ServerVerificationOperation | None: ...

    @abstractmethod
    async def get_for_update(self, operation_id: UUID) -> ServerVerificationOperation | None: ...

    @abstractmethod
    async def save(self, operation: ServerVerificationOperation) -> None: ...


class ServerConfigurationRepository(ABC):
    @abstractmethod
    async def add(self, operation: ServerConfigurationOperation) -> bool: ...

    @abstractmethod
    async def get_active(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerConfigurationOperation | None: ...

    @abstractmethod
    async def get_active_for_update(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerConfigurationOperation | None: ...

    @abstractmethod
    async def get_latest(
        self, *, organization_id: UUID, server_id: UUID
    ) -> ServerConfigurationOperation | None: ...

    @abstractmethod
    async def get_by_id(
        self, *, organization_id: UUID, server_id: UUID, operation_id: UUID
    ) -> ServerConfigurationOperation | None: ...

    @abstractmethod
    async def get_for_update(self, operation_id: UUID) -> ServerConfigurationOperation | None: ...

    @abstractmethod
    async def save(self, operation: ServerConfigurationOperation) -> None: ...


class AwsCustomerConnectionRepository(ABC):
    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def add(self, connection: AwsCustomerConnection) -> bool: ...

    @abstractmethod
    async def get(
        self, *, organization_id: UUID, connection_id: UUID
    ) -> AwsCustomerConnection | None: ...

    @abstractmethod
    async def get_for_update(
        self, *, organization_id: UUID, connection_id: UUID
    ) -> AwsCustomerConnection | None: ...

    @abstractmethod
    async def save(self, connection: AwsCustomerConnection, *, expected_version: int) -> bool: ...


class AwsCustomerConnectionAccess(Protocol):
    """Persist a verified AWS connection in one authorized ACTION transaction."""

    async def add(
        self,
        connection: AwsCustomerConnection,
        *,
        principal: AuthenticatedPrincipal,
        operation: Command[Any] | Query[Any],
    ) -> bool: ...


class TerraformStackRepository(ABC):
    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def add(self, stack: TerraformStack) -> bool: ...

    @abstractmethod
    async def get(self, *, organization_id: UUID, stack_id: UUID) -> TerraformStack | None: ...

    @abstractmethod
    async def get_for_update(
        self, *, organization_id: UUID, stack_id: UUID
    ) -> TerraformStack | None: ...

    @abstractmethod
    async def list(
        self,
        *,
        organization_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[TerraformStack, ...]: ...

    @abstractmethod
    async def save(self, stack: TerraformStack, *, expected_version: int) -> bool: ...


class TerraformRunRepository(ABC):
    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def add(self, run: TerraformRun) -> bool: ...

    @abstractmethod
    async def get(self, *, organization_id: UUID, run_id: UUID) -> TerraformRun | None: ...

    @abstractmethod
    async def get_for_update(self, run_id: UUID) -> TerraformRun | None: ...

    @abstractmethod
    async def get_active_for_stack(
        self, *, organization_id: UUID, stack_id: UUID
    ) -> TerraformRun | None: ...

    @abstractmethod
    async def list_for_stack(
        self,
        *,
        organization_id: UUID,
        stack_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[TerraformRun, ...]: ...

    @abstractmethod
    async def save(self, run: TerraformRun) -> None: ...


class AwsConnectionVerifier(ABC):
    @abstractmethod
    async def verify(self, connection: AwsCustomerConnection) -> str: ...


class AwsConnectionVerificationError(Exception):
    """AWS role or state bucket failed the customer connection checks."""
