"""Stable public contracts exposed by the Hub bounded context."""

from abc import ABC, abstractmethod
from uuid import UUID

from backend_core.mediator import Command, Query
from backend_core.result import Result


class HubFacade(ABC):
    @abstractmethod
    async def execute[ResultT](self, command: Command[ResultT]) -> Result[ResultT]: ...

    @abstractmethod
    async def execute_internal[ResultT](self, command: Command[ResultT]) -> Result[ResultT]: ...

    @abstractmethod
    async def query[ResultT](self, query: Query[ResultT]) -> Result[ResultT]: ...


class HubAccountDeactivation(ABC):
    """Transaction-compatible Hub membership policy for Identity deactivation."""

    @abstractmethod
    async def allow_user_deactivation(self, user_id: UUID) -> bool: ...

    @abstractmethod
    async def demote_user_admin_memberships(self, user_id: UUID) -> None: ...
