"""Public, versioned Hub execution messages."""

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ExecutionMessage:
    topic: str
    message_id: UUID
    payload: dict[str, str | int]
