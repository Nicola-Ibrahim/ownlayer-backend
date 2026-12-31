"""Private, typed entry point for independent server verification execution."""

from abc import ABC, abstractmethod
from uuid import UUID

from backend_core.result import Result
from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
    ServerConfigurationContext,
    ServerConfigurationContextRequest,
    ServerConfigurationResultMessage,
    ServerVerificationContext,
    ServerVerificationResultMessage,
    TerraformExecutionContext,
    TerraformExecutionContextRequest,
    TerraformExecutionResultMessage,
)

__all__ = ["ServerVerificationContext", "ServerVerificationExecution"]


class ServerVerificationExecution(ABC):
    @abstractmethod
    async def get_hosting_server_credential_context(
        self, request: HostingServerCredentialContextRequest
    ) -> Result[HostingServerCredentialContext]: ...

    @abstractmethod
    async def get_server_verification_context(
        self, *, operation_id: UUID, generation: int, expected_server_version: int
    ) -> Result[ServerVerificationContext]: ...

    @abstractmethod
    async def apply_server_verification_result(
        self, message: ServerVerificationResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def get_server_configuration_context(
        self, request: ServerConfigurationContextRequest
    ) -> Result[ServerConfigurationContext]: ...

    @abstractmethod
    async def get_terraform_execution_context(
        self, request: TerraformExecutionContextRequest
    ) -> Result[TerraformExecutionContext]: ...

    @abstractmethod
    async def apply_server_configuration_result(
        self, message: ServerConfigurationResultMessage
    ) -> Result[None]: ...

    @abstractmethod
    async def apply_terraform_execution_result(
        self, message: TerraformExecutionResultMessage
    ) -> Result[None]: ...
