"""SQLAlchemy transaction execution behind the shared UnitOfWork contract."""

from collections.abc import Awaitable, Callable
from typing import TypeVar

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from shared.application.interfaces.unit_of_work import UnitOfWork
from shared.db.errors import translate_database_error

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
