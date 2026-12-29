"""Hub application contract for scheduling durable outbound messages."""

from datetime import datetime
from typing import Protocol

from shared.contracts.hub import HubMessage


class TransactionalOutbox(Protocol):
    async def schedule(
        self, message: HubMessage, *, available_at: datetime | None = None
    ) -> None: ...


__all__ = ["TransactionalOutbox"]
