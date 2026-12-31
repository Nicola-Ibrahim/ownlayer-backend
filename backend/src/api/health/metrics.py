"""Operational metrics application port."""

from abc import ABC, abstractmethod


class OperationalMetrics(ABC):
    @abstractmethod
    async def render(self, authorization: str | None, client_host: str) -> str: ...
