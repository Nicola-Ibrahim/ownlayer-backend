"""Typed preparation, deferred work, and optional persistence contracts."""

from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

from shared.result import Result

OperationT = TypeVar("OperationT", contravariant=True)
DeferredT = TypeVar("DeferredT")
ResultT = TypeVar("ResultT", covariant=True)

type DeferredExecution[ValueT] = Callable[[], Awaitable[ValueT]]


class StagedHandler[OperationT, DeferredT](Protocol):
    async def prepare(self, operation: OperationT) -> DeferredExecution[DeferredT]: ...


class StagedPersistence[OperationT, DeferredT, ResultT](Protocol):
    async def persist(self, operation: OperationT, result: DeferredT) -> Result[ResultT]: ...
