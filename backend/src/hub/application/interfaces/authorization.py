"""Trusted business facts used to form OPA authorization requests."""

from abc import ABC, abstractmethod
from typing import Any
from uuid import UUID

from backend_core.authorization.contracts import AuthorizationRequest
from backend_core.mediator.messages import Command, Query


class AuthorizationRepository(ABC):
    @abstractmethod
    async def read(
        self, *, subject_id: UUID, operation: Command[Any] | Query[Any]
    ) -> AuthorizationRequest: ...
