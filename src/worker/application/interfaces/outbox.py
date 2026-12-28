"""Worker recovery contract for durable Hub messages."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import datetime, timedelta

from hub.application.messages import HubMessage


class OutboxRecovery(ABC):
    """Atomically rearm a bounded batch of durable worker wake-up messages."""

    @abstractmethod
    async def rearm(
        self, messages: Sequence[HubMessage], *, now: datetime, cooldown: timedelta
    ) -> int: ...
