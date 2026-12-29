"""Small contracts used by the independently deployed verification worker."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class VerificationContextRequest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    operation_id: UUID
    generation: int
    expected_server_version: int


class VerificationContext(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    server_id: UUID
    organization_id: UUID
    expected_server_version: int
    hostname: str
    port: int
    username: str
    host_key_fingerprint: str
    private_key: SecretStr = Field(repr=False)


@dataclass(frozen=True, slots=True)
class VerificationServer:
    hostname: str
    port: int
    username: str
    host_key_fingerprint: str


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
    async def due_executions(
        self, *, limit: int = 100
    ) -> tuple[tuple[UUID, int, int, datetime], ...]: ...
