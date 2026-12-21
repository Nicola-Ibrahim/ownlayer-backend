"""Adapt outbox topics to task definitions owned by their bounded contexts."""

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID


class TaskiqOutboxPublisher:
    def __init__(self, find_task: Callable[[str], Any | None]) -> None:
        self._find_task = find_task

    async def publish(self, topic: str, payload: Mapping[str, Any], message_id: UUID) -> None:
        task = self._find_task(topic)
        if task is None:
            raise ValueError("Unsupported outbox task topic")
        kicker = task.kicker()
        await kicker.with_task_id(str(message_id)).kiq(**dict(payload))
