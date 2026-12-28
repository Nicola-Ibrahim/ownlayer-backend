"""Shared transactional outbox persistence models."""

from shared.outbox.model import OutboxMessage, OutboxStatus

__all__ = ["OutboxMessage", "OutboxStatus"]
