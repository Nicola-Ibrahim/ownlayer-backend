"""Stable public contracts exposed by the Hub bounded context."""

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from typing import TypeVar
from uuid import UUID

from pydantic import JsonValue

from shared.mediator import Command, Query
from shared.result import Result

ResultT = TypeVar("ResultT")


class HubFacade(ABC):
    @abstractmethod
    async def execute(self, command: Command[ResultT]) -> Result[ResultT]: ...

    @abstractmethod
    async def query(self, query: Query[ResultT]) -> Result[ResultT]: ...

    @abstractmethod
    def stream_operation_progress(
        self, project_id: UUID, operation_id: UUID
    ) -> AsyncGenerator[Result[dict[str, JsonValue]], None]: ...


class GitHubWebhookProcessor(ABC):
    """Narrow entry point for GitHub's verified pull request callback."""

    @abstractmethod
    async def process_closed_pull_request(
        self,
        *,
        provider_repository_id: str,
        pull_request_number: int,
        delivery_id: UUID,
    ) -> Result[None]: ...


class HubAccountDeactivation(ABC):
    """Transaction-compatible Hub membership policy for Identity deactivation."""

    @abstractmethod
    async def allow_user_deactivation(self, user_id: UUID) -> bool: ...

    @abstractmethod
    async def demote_user_admin_memberships(self, user_id: UUID) -> None: ...
