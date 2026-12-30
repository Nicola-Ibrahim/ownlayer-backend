"""Contracts for customer server verification and configuration jobs."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from hub.messages import ExecutionMessage

if TYPE_CHECKING:
    from hub.domain.infrastructure.server import CustomerVps, SshPrivateKey
    from hub.domain.infrastructure.server_configuration import ServerConfigurationOperation


@dataclass(frozen=True, slots=True)
class VerificationServer:
    hostname: str
    port: int
    username: str
    host_key_fingerprint: str
    server_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class VerificationObservation:
    address: str
    operating_system: str
    distribution: str
    os_version: str
    architecture: str
    cpu_count: int
    memory_bytes: int
    available_storage_bytes: int
    docker_version: str | None

    def as_payload(self) -> dict[str, object]:
        return {
            "address": self.address,
            "operating_system": self.operating_system,
            "distribution": self.distribution,
            "os_version": self.os_version,
            "architecture": self.architecture,
            "cpu_count": self.cpu_count,
            "memory_bytes": self.memory_bytes,
            "available_storage_bytes": self.available_storage_bytes,
            "docker_version": self.docker_version,
        }


@dataclass(frozen=True, slots=True)
class WorkerPrivateKey:
    value: str = field(repr=False)


class VpsVerificationError(Exception):
    """Safe provider failure without remote output or credential material."""


class VpsVerificationProvider:
    async def verify(
        self, server: VerificationServer, private_key: WorkerPrivateKey
    ) -> VerificationObservation:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class VerificationExecution:
    operation_id: UUID
    generation: int
    expected_server_version: int
    attempts: int
    status: str
    next_attempt_at: datetime
    deadline_at: datetime
    claim_token: UUID | None
    claim_expires_at: datetime | None


class ServerVerificationExecution(ABC):
    @abstractmethod
    async def accept(
        self,
        operation_id: UUID,
        generation: int,
        expected_server_version: int,
        deadline_at: datetime,
    ) -> bool | None: ...

    @abstractmethod
    async def claim(self, operation_id: UUID, generation: int) -> VerificationExecution | None: ...

    @abstractmethod
    async def finish(
        self,
        execution: VerificationExecution,
        *,
        outcome: str,
        error_code: str | None = None,
        observations: dict[str, object] | None = None,
    ) -> bool: ...

    @abstractmethod
    async def recover_due(self, *, limit: int = 100) -> int: ...


class ServerCredentialCipherError(Exception):
    """Credential could not be resolved using the configured Worker key."""


class ServerCredentialCipher(ABC):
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
class ServerConfigurationCandidate:
    operation: ServerConfigurationOperation
    observed_at: datetime
    server: CustomerVps | None
    credential_ciphertext: bytes | None
    credential_key_id: str | None


class ServerConfigurationExecution(ABC):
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
