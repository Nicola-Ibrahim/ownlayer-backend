from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from backend_core.result import Result
from hub.application.interfaces.resources import ResourceRepository
from hub.application.shared.errors import resource_not_found


class GetResourceOperationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    resource_id: UUID
    action: str
    status: str
    attempts: int
    next_attempt_at: datetime
    error_code: str | None


class OperationProgressSubscription(ABC):
    """Wake-up hints; committed operation snapshots remain authoritative."""

    @abstractmethod
    async def wait(self, timeout: float) -> bool: ...


class OperationProgressReader(ABC):
    @abstractmethod
    async def read(
        self, project_id: UUID, operation_id: UUID
    ) -> Result[GetResourceOperationResult]: ...

    @abstractmethod
    def subscribe(
        self, project_id: UUID, operation_id: UUID
    ) -> AbstractAsyncContextManager[OperationProgressSubscription]: ...

    @abstractmethod
    def updates(
        self, project_id: UUID, operation_id: UUID
    ) -> AsyncGenerator[Result[GetResourceOperationResult]]: ...


class GetResourceOperationQuery(BaseModel, Query[GetResourceOperationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.operations.get", resource="resource"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    operation_id: UUID


@query_handler(GetResourceOperationQuery)
class GetResourceOperationHandler:
    def __init__(self, repository: ResourceRepository) -> None:
        self.repository = repository

    async def execute(self, query: GetResourceOperationQuery) -> GetResourceOperationResult:
        result = await self.repository.find_operation(
            query.operation_id, project_id=query.project_id
        )
        if result is None:
            raise resource_not_found()
        return result
