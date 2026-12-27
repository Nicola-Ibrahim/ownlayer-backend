"""Database completion only; repositories and domain policies belong to contexts."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

from psycopg import OperationalError as PsycopgOperationalError
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from shared.application.interfaces.unit_of_work import UnitOfWork
from shared.db.errors import (
    DatabaseCheckViolation,
    DatabaseConcurrencyConflict,
    DatabaseFailure,
    DatabaseForeignKeyViolation,
    DatabaseIntegrityViolation,
    DatabaseUnavailable,
    DatabaseUniqueViolation,
)

T = TypeVar("T")


class SQLAlchemyUnitOfWork(UnitOfWork):
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.committed = False
        self._used = False

    async def run(self, action: Callable[[], Awaitable[T]]) -> T:
        if self._used:
            raise RuntimeError("A unit of work executes one operation; enter a new scope.")
        self._used = True
        try:
            await self.session.begin()
            value = await action()
            await self.session.commit()
            self.committed = True
            return value
        except BaseException as error:
            primary: BaseException = error
            if isinstance(error, SQLAlchemyError):
                original = error.orig if isinstance(error, DBAPIError) else error
                sqlstate = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
                diagnostic = getattr(original, "diag", None)
                constraint = getattr(diagnostic, "constraint_name", None)
                details = {
                    key: value
                    for key, value in (("sqlstate", sqlstate), ("constraint", constraint))
                    if isinstance(value, str)
                }
                if isinstance(error, StaleDataError) or sqlstate in {
                    "40001",
                    "40P01",
                    "55P03",
                }:
                    primary = DatabaseConcurrencyConflict(details=details)
                elif isinstance(error, IntegrityError):
                    if sqlstate == "23505":
                        primary = DatabaseUniqueViolation(details=details)
                    elif sqlstate == "23503":
                        primary = DatabaseForeignKeyViolation(details=details)
                    elif sqlstate == "23514":
                        primary = DatabaseCheckViolation(details=details)
                    else:
                        primary = DatabaseIntegrityViolation(details=details)
                elif (
                    (isinstance(error, DBAPIError) and error.connection_invalidated)
                    or (isinstance(sqlstate, str) and sqlstate.startswith("08"))
                    or sqlstate in {"57P01", "57P02", "57P03"}
                    or isinstance(original, ConnectionError | TimeoutError)
                    or isinstance(original, PsycopgOperationalError)
                ):
                    primary = DatabaseUnavailable(details=details)
                else:
                    primary = DatabaseFailure(details=details)
            try:
                await asyncio.wait_for(self.session.rollback(), timeout=3)
            except BaseException:
                primary.add_note("Database rollback failed; the original failure was preserved.")
            if primary is not error:
                raise primary from error
            raise
