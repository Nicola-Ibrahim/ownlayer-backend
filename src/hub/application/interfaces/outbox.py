"""Transactional delivery port for Hub application messages."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import datetime, timedelta

from hub.application.messages import HubMessage


class TransactionalOutbox(ABC):
    """Write a message inside the current application action transaction."""

    @abstractmethod
    async def schedule(
        self, message: HubMessage, *, available_at: datetime | None = None
    ) -> None: ...

    @abstractmethod
    async def rearm(self, message: HubMessage, *, now: datetime, cooldown: timedelta) -> bool: ...


class OutboxRecovery(ABC):
    """Atomically rearm a bounded batch of durable worker wake-up messages."""

    @abstractmethod
    async def rearm(
        self, messages: Sequence[HubMessage], *, now: datetime, cooldown: timedelta
    ) -> int: ...
