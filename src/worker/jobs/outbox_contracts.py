"""Worker recovery contract for durable Hub messages."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Protocol

from ownlayer_contracts import (
    ExecutionMessage,
)


class OutboxRecovery(ABC):
    """Atomically rearm durable worker wake-up messages using database time."""

    @abstractmethod
    async def rearm(self, messages: Sequence[ExecutionMessage], *, cooldown: timedelta) -> int: ...

    @abstractmethod
    async def recover_hosting_mutations(self, *, cooldown: timedelta) -> int: ...

    @abstractmethod
    async def recover_external_source_operations(self, *, cooldown: timedelta) -> int: ...


class WorkerOutbox(Protocol):
    """Worker outbox operations that use its current database transaction."""

    async def schedule(
        self, message: ExecutionMessage, *, available_at: datetime | None = None
    ) -> None: ...

    async def rearm(
        self, message: ExecutionMessage, *, now: datetime, cooldown: timedelta
    ) -> bool: ...
