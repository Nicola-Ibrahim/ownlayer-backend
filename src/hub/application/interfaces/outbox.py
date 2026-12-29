"""Application transaction contract for durable outbound messages."""

from shared.contracts.outbox import TransactionalOutbox

__all__ = ["TransactionalOutbox"]
