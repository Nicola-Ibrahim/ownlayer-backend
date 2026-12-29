"""Worker recovery contract for durable Hub messages."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import timedelta

from shared.contracts.hub import HubMessage
from shared.contracts.outbox import TransactionalOutbox


class OutboxRecovery(ABC):
    """Atomically rearm durable worker wake-up messages using database time."""

    @abstractmethod
    async def rearm(self, messages: Sequence[HubMessage], *, cooldown: timedelta) -> int: ...

    @abstractmethod
    async def recover_hosting_mutations(self, *, cooldown: timedelta) -> int: ...

    @abstractmethod
    async def recover_external_source_operations(self, *, cooldown: timedelta) -> int: ...


class WorkerOutbox(TransactionalOutbox):
    """Outbox operations that participate in an existing Worker transaction."""
