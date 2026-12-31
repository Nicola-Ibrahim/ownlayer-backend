"""Scope-local command and query handler resolution."""

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, cast

from backend_core.mediator.messages import Command, Query
from backend_core.mediator.registry import HandlerRegistry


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

    async def execute[ResponseT](
        self,
        command_or_query: Command[ResponseT] | Query[ResponseT],
    ) -> ResponseT:
        registration = self._registry.registration_for(command_or_query)
        handler = cast(_Handler[ResponseT], await self._resolve(registration.handler_type))
        return await handler.execute(command_or_query)
