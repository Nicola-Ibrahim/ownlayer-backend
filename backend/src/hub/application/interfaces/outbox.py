"""Hub application port for transaction-scoped durable message writes."""

from datetime import datetime
from typing import Protocol

from ownlayer_contracts import ExecutionMessage


class TransactionalOutbox(Protocol):
    async def schedule(
        self, message: ExecutionMessage, *, available_at: datetime | None = None
    ) -> None: ...


__all__ = ["TransactionalOutbox"]
