"""Customer-owned infrastructure persistence, credentials, and verification ports."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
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
    TerraformRunStage,
)
from hub.domain.infrastructure.terraform_stack import (
    TerraformStack,
)

MAX_SSH_PRIVATE_KEY_LENGTH = 16_384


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
    async def list(self, *, organization_id: UUID) -> tuple[CustomerVps, ...]: ...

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
    async def get_for_update(self, operation_id: UUID) -> ServerVerificationOperation | None: ...

    @abstractmethod
    async def save(self, operation: ServerVerificationOperation) -> None: ...


class ServerVerificationScheduler(ABC):
    @abstractmethod
    async def schedule(self, operation_id: UUID, *, available_at: datetime) -> None: ...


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
    async def get_for_update(self, operation_id: UUID) -> ServerConfigurationOperation | None: ...

    @abstractmethod
    async def save(self, operation: ServerConfigurationOperation) -> None: ...


class ServerConfigurationScheduler(ABC):
    @abstractmethod
    async def schedule(self, operation_id: UUID, *, available_at: datetime) -> None: ...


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
    async def list(self, *, organization_id: UUID) -> tuple[TerraformStack, ...]: ...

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
        self, *, organization_id: UUID, stack_id: UUID
    ) -> tuple[TerraformRun, ...]: ...

    @abstractmethod
    async def save(self, run: TerraformRun) -> None: ...


class TerraformRunScheduler(ABC):
    @abstractmethod
    async def schedule(
        self,
        run_id: UUID,
        *,
        stage: TerraformRunStage,
        dispatch_generation: int,
        available_at: datetime,
    ) -> None: ...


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


class AwsConnectionVerifier(ABC):
    @abstractmethod
    async def verify(self, connection: AwsCustomerConnection) -> str: ...


class AwsConnectionVerificationError(Exception):
    """AWS role or state bucket failed the customer connection checks."""
