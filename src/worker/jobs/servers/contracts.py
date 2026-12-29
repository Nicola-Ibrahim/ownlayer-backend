"""Customer-owned infrastructure persistence, credentials, and verification ports."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from hub.domain.infrastructure.server import CustomerVps, SshPrivateKey, VpsInspection
from hub.domain.infrastructure.server_configuration import ServerConfigurationOperation
from hub.domain.infrastructure.server_verification import ServerVerificationOperation
from hub.messages import ExecutionMessage


class ServerCredentialCipherError(Exception):
    """Credential could not be resolved using the configured Worker key."""


class ServerCredentialCipher(ABC):
    @property
    @abstractmethod
    def key_id(self) -> str: ...

    @abstractmethod
    def decrypt(
        self,
        *,
        server_id: UUID,
        organization_id: UUID,
        ciphertext: bytes,
        key_id: str,
    ) -> SshPrivateKey: ...


__all__ = [
    "ServerConfigurationExecution",
    "ServerCredentialCipher",
    "ServerCredentialCipherError",
    "ServerVerificationExecution",
    "SshPrivateKey",
]


class VpsVerificationProvider(ABC):
    @abstractmethod
    async def verify(self, server: CustomerVps, private_key: SshPrivateKey) -> VpsInspection: ...


class VpsVerificationError(Exception):
    """Safe provider failure without remote output or credential material."""


@dataclass(frozen=True, slots=True)
class ServerVerificationCandidate:
    operation: ServerVerificationOperation
    observed_at: datetime
    server: CustomerVps | None
    credential_ciphertext: bytes | None
    credential_key_id: str | None


class ServerVerificationExecution(ABC):
    """Persistence phases for durable verification execution."""

    @abstractmethod
    async def load(self, operation_id: UUID) -> ServerVerificationCandidate | None: ...

    @abstractmethod
    async def current_time(self) -> datetime: ...

    @abstractmethod
    async def persist(
        self,
        *,
        expected: ServerVerificationOperation,
        operation: ServerVerificationOperation,
        expected_server_version: int | None = None,
        server: CustomerVps | None = None,
        message: ExecutionMessage | None = None,
        available_at: datetime | None = None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_ids(self, *, now: datetime, limit: int) -> tuple[UUID, ...]: ...


@dataclass(frozen=True, slots=True)
class ServerConfigurationCandidate:
    operation: ServerConfigurationOperation
    observed_at: datetime
    server: CustomerVps | None
    credential_ciphertext: bytes | None
    credential_key_id: str | None


class ServerConfigurationExecution(ABC):
    """Persistence phases for durable customer server configuration."""

    @abstractmethod
    async def load(self, operation_id: UUID) -> ServerConfigurationCandidate | None: ...

    @abstractmethod
    async def persist(
        self,
        *,
        expected: ServerConfigurationOperation,
        operation: ServerConfigurationOperation,
        expected_server_version: int | None = None,
        message: ExecutionMessage | None = None,
        available_at: datetime | None = None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_ids(self, *, now: datetime, limit: int) -> tuple[UUID, ...]: ...

    @abstractmethod
    async def current_time(self) -> datetime: ...


class ServerConfigurationError(Exception):
    """Safe failure from the approved, bounded customer VPS configurator."""


class ServerConfigurator(ABC):
    @abstractmethod
    async def configure(
        self,
        server: CustomerVps,
        private_key: SshPrivateKey,
        *,
        deployment_public_key: str | None,
    ) -> None: ...
