"""Run one callback in a fresh ACTION scope and its UnitOfWork."""

from collections.abc import Awaitable, Callable, Mapping
from typing import TypeVar, cast

from dishka import AsyncContainer, Scope

from shared.application.interfaces.unit_of_work import UnitOfWork

ResponseT = TypeVar("ResponseT")


async def execute_in_action[ResponseT](
    container: AsyncContainer,
    action: Callable[[AsyncContainer], Awaitable[ResponseT]],
    context: Mapping[type[object], object] | None = None,
) -> ResponseT:
    async with container(
        scope=Scope.ACTION, context=None if context is None else dict(context)
    ) as action_container:
        unit = cast(UnitOfWork, await action_container.get(UnitOfWork))
        return await unit.run(lambda: action(action_container))
