"""Application-facing contract for atomic asynchronous operations."""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable


class UnitOfWork(ABC):
    @abstractmethod
    async def run[T](self, action: Callable[[], Awaitable[T]]) -> T: ...
