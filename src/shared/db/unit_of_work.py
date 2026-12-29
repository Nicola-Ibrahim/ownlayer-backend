"""SQLAlchemy transaction and Dishka ACTION-scope execution."""

from collections.abc import Awaitable, Callable, Mapping
from typing import TypeVar, cast

from dishka import AsyncContainer, Scope
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from shared.db.errors import translate_database_error
from shared.unit_of_work import UnitOfWork

T = TypeVar("T")


class SQLAlchemyUnitOfWork(UnitOfWork):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._used = False

    async def run(self, action: Callable[[], Awaitable[T]]) -> T:
        if self._used:
            raise RuntimeError("A unit of work executes one operation; enter a new scope.")
        self._used = True
        action_error: BaseException | None = None
        try:
            async with self._session.begin():
                try:
                    return await action()
                except BaseException as error:
                    action_error = error
                    raise
        except BaseException as error:
            primary = error
            if action_error is not None and error is not action_error:
                action_error.add_note(
                    "Database rollback failed; the original failure was preserved."
                )
                primary = action_error
            if isinstance(primary, SQLAlchemyError):
                raise translate_database_error(primary) from primary
            if primary is not error:
                raise primary from error
            raise


async def execute_in_action[ResponseT](
    container: AsyncContainer,
    action: Callable[[AsyncContainer], Awaitable[ResponseT]],
    context: Mapping[type[object], object] | None = None,
) -> ResponseT:
    """Run one callback in a fresh ACTION scope and its UnitOfWork."""
    async with container(
        scope=Scope.ACTION, context=None if context is None else dict(context)
    ) as action_container:
        unit = cast(UnitOfWork, await action_container.get(UnitOfWork))
        return await unit.run(lambda: action(action_container))
