"""Typed durable messages emitted by Hub application use cases."""

from collections.abc import Mapping
from typing import Any, Protocol
from uuid import UUID


class HubMessage(Protocol):
    @property
    def topic(self) -> str: ...

    @property
    def message_id(self) -> UUID: ...

    def payload(self) -> Mapping[str, Any]: ...
