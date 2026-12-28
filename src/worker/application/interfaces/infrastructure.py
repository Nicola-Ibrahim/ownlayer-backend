"""Customer-owned infrastructure persistence, credentials, and verification ports."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from hub.application.interfaces.infrastructure import SshPrivateKey
from hub.application.messages import HubMessage
from hub.domain.infrastructure.aws_connection import (
    AwsCustomerConnection,
)
from hub.domain.infrastructure.server import CustomerVps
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
    pass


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
        message: HubMessage | None = None,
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
        message: HubMessage | None = None,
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


@dataclass(frozen=True, slots=True)
class TerraformExecutionCandidate:
    run: TerraformRun
    stack: TerraformStack | None
    connection: AwsCustomerConnection | None
    observed_at: datetime


class TerraformExecution(ABC):
    """Persistence phases for durable Terraform plan and apply execution."""

    @abstractmethod
    async def load(self, run_id: UUID) -> TerraformExecutionCandidate | None: ...

    @abstractmethod
    async def persist(
        self,
        *,
        expected: TerraformRun,
        run: TerraformRun,
        expected_stack_version: int,
        expected_connection_version: int | None = None,
        stack: TerraformStack | None = None,
        message: HubMessage | None = None,
        available_at: datetime | None = None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_ids(self, *, now: datetime, limit: int) -> tuple[UUID, ...]: ...

    @abstractmethod
    async def current_time(self) -> datetime: ...


@dataclass(frozen=True, slots=True)
class TerraformPlanArtifact:
    storage_key: str
    digest: str
    summary: tuple[str, ...]


class TerraformExecutorError(Exception):
    """Safe infrastructure execution failure with a stable business error code."""

    def __init__(self, error_code: str) -> None:
        if not error_code or not error_code.replace("_", "").isalnum():
            raise ValueError("Terraform execution error code is invalid")
        super().__init__(error_code)
        self.error_code = error_code


class TerraformExecutor(ABC):
    @abstractmethod
    async def plan(
        self, connection: AwsCustomerConnection, stack: TerraformStack, run: TerraformRun
    ) -> TerraformPlanArtifact: ...

    @abstractmethod
    async def apply(
        self, connection: AwsCustomerConnection, stack: TerraformStack, run: TerraformRun
    ) -> dict[str, str]: ...
