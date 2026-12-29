"""Hub application contract for scheduling durable outbound messages."""

from datetime import datetime
from typing import Protocol

from hub.messages import ExecutionMessage


class TransactionalOutbox(Protocol):
    async def schedule(
        self, message: ExecutionMessage, *, available_at: datetime | None = None
    ) -> None: ...


__all__ = ["TransactionalOutbox"]
