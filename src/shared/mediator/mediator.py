"""Scope-local command and query handler resolution."""

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, cast

from shared.mediator.errors import UnsupportedCommandOrQuery
from shared.mediator.messages import Command, Query
from shared.mediator.registry import HandlerRegistry
from shared.mediator.staged import StagedHandler, StagedPersistence


class _Handler[ResponseT](Protocol):
    async def execute(
        self, command_or_query: Command[ResponseT] | Query[ResponseT]
    ) -> ResponseT: ...


class Mediator:
    """Resolve only the selected handler from the active dependency scope."""

    def __init__(
        self,
        registry: HandlerRegistry,
        resolve: Callable[[type[Any]], Awaitable[Any]],
    ) -> None:
        self._registry = registry
        self._resolve = resolve

    async def execute[ResponseT](self, command: Command[ResponseT]) -> ResponseT:
        if not isinstance(command, Command):
            raise UnsupportedCommandOrQuery("Unsupported command")
        return await self.dispatch(command)

    async def query[ResponseT](self, query: Query[ResponseT]) -> ResponseT:
        if not isinstance(query, Query):
            raise UnsupportedCommandOrQuery("Unsupported query")
        return await self.dispatch(query)

    async def dispatch[ResponseT](
        self, command_or_query: Command[ResponseT] | Query[ResponseT]
    ) -> ResponseT:
        registration = self._registry.registration_for(command_or_query)
        if registration.staged:
            raise UnsupportedCommandOrQuery(
                "Staged operations require the secured execution boundary"
            )
        handler = cast(_Handler[ResponseT], await self._resolve(registration.handler_type))
        return await handler.execute(command_or_query)

    async def resolve_staged[OperationT, DeferredT, ResultT](
        self, operation: OperationT
    ) -> StagedHandler[OperationT, DeferredT] | StagedPersistence[OperationT, DeferredT, ResultT]:
        registration = self._registry.registration_for(operation)
        if not registration.staged:
            raise UnsupportedCommandOrQuery("Ordinary operations cannot use staged dispatch")
        return cast(
            StagedHandler[OperationT, DeferredT]
            | StagedPersistence[OperationT, DeferredT, ResultT],
            await self._resolve(registration.handler_type),
        )
