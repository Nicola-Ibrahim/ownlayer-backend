"""Typed boundary between transactional preparation and provider I/O."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol, TypeVar

OperationT = TypeVar("OperationT", contravariant=True)
ProviderResultT = TypeVar("ProviderResultT")
PersistResultT = TypeVar("PersistResultT", covariant=True)


@dataclass(frozen=True, slots=True)
class ExternalCall[ProviderResultT]:
    """Immutable provider call prepared from ACTION-scoped trusted data."""

    invoke: Callable[[], Awaitable[ProviderResultT]]

    async def execute(self) -> ProviderResultT:
        return await self.invoke()


class ExternalProviderOperation[OperationT, ProviderResultT](Protocol):
    async def prepare_external(self, operation: OperationT) -> ExternalCall[ProviderResultT]: ...


class ExternalResultPersistence[OperationT, ProviderResultT, PersistResultT](Protocol):
    async def persist_external(
        self, operation: OperationT, provider_result: ProviderResultT
    ) -> PersistResultT: ...


class ExternalFailurePersistence[OperationT](Protocol):
    async def fail_external(self, operation: OperationT, error: Exception) -> None: ...
