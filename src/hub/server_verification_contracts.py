"""Private, typed entry point for independent server verification execution."""

from abc import ABC, abstractmethod
from uuid import UUID

from ownlayer_contracts.infrastructure import (
    ServerVerificationContext,
    ServerVerificationResultMessage,
)
from shared.result import Result

__all__ = ["ServerVerificationContext", "ServerVerificationExecution"]


class ServerVerificationExecution(ABC):
    @abstractmethod
    async def get_server_verification_context(
        self, *, operation_id: UUID, generation: int, expected_server_version: int
    ) -> Result[ServerVerificationContext]: ...

    @abstractmethod
    async def apply_server_verification_result(
        self, message: ServerVerificationResultMessage
    ) -> Result[None]: ...
