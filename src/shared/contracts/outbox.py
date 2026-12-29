"""Transactional outbox operations shared by application and worker runtimes."""

from abc import ABC, abstractmethod
from datetime import datetime, timedelta

from shared.contracts.hub import HubMessage


class TransactionalOutbox(ABC):
    """Schedule or rearm a durable message in the current transaction."""

    @abstractmethod
    async def schedule(
        self, message: HubMessage, *, available_at: datetime | None = None
    ) -> None: ...

    @abstractmethod
    async def rearm(self, message: HubMessage, *, now: datetime, cooldown: timedelta) -> bool: ...
