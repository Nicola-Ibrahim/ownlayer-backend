"""Safe database failures shared by the transaction and API boundaries."""

from collections.abc import Iterator, Mapping

from psycopg import OperationalError as PsycopgOperationalError
from sqlalchemy.exc import (
    DBAPIError,
    DisconnectionError,
    IntegrityError,
    SQLAlchemyError,
)
from sqlalchemy.exc import (
    TimeoutError as SQLAlchemyPoolTimeout,
)
from sqlalchemy.orm.exc import StaleDataError


class DatabaseFailure(Exception):
    """Base for database failures with a stable code and sanitized details."""

    def __init__(
        self,
        message: str = "The database operation could not be completed",
        *,
        code: str = "database_failure",
        details: Mapping[str, str] | None = None,
    ) -> None:
        self.message = message
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


class DatabaseUnavailable(DatabaseFailure):
    """A database connection or server is temporarily unavailable."""

    def __init__(self, *, details: Mapping[str, str] | None = None) -> None:
        super().__init__(
            "Database unavailable",
            code="database_unavailable",
            details=details,
        )


class DatabaseConcurrencyConflict(DatabaseFailure):
    """A transaction lost an optimistic or PostgreSQL serialization race."""

    def __init__(self, *, details: Mapping[str, str] | None = None) -> None:
        super().__init__(
            "Database operation conflicted with a concurrent update",
            code="database_concurrency_conflict",
            details=details,
        )


class DatabaseUniqueViolation(DatabaseFailure):
    """A unique database constraint rejected an insert or update."""

    def __init__(self, *, details: Mapping[str, str] | None = None) -> None:
        super().__init__(
            "Database uniqueness constraint rejected the operation",
            code="database_unique_violation",
            details=details,
        )


class DatabaseForeignKeyViolation(DatabaseFailure):
    """A foreign-key constraint rejected a database write."""

    def __init__(self, *, details: Mapping[str, str] | None = None) -> None:
        super().__init__(
            "Database relationship constraint rejected the operation",
            code="database_foreign_key_violation",
            details=details,
        )


class DatabaseCheckViolation(DatabaseFailure):
    """A database check constraint rejected a database write."""

    def __init__(self, *, details: Mapping[str, str] | None = None) -> None:
        super().__init__(
            "Database state constraint rejected the operation",
            code="database_check_violation",
            details=details,
        )


class DatabaseIntegrityViolation(DatabaseFailure):
    """An integrity violation not covered by a more specific database error."""

    def __init__(self, *, details: Mapping[str, str] | None = None) -> None:
        super().__init__(
            "Database integrity constraint rejected the operation",
            code="database_integrity_violation",
            details=details,
        )


def translate_database_error(error: SQLAlchemyError) -> DatabaseFailure:
    """Translate a SQLAlchemy failure into a safe, stable database error."""
    chain = tuple(_exception_chain(error))
    sqlstate = _sqlstate(chain)
    constraint = _constraint_name(chain)
    details = {
        key: value
        for key, value in (("sqlstate", sqlstate), ("constraint", constraint))
        if value is not None
    }

    if isinstance(error, StaleDataError) or sqlstate in {"40001", "40P01", "55P03"}:
        return DatabaseConcurrencyConflict(details=details)
    if sqlstate == "23505":
        return DatabaseUniqueViolation(details=details)
    if sqlstate == "23503":
        return DatabaseForeignKeyViolation(details=details)
    if sqlstate == "23514":
        return DatabaseCheckViolation(details=details)
    if isinstance(error, IntegrityError) or (sqlstate is not None and sqlstate.startswith("23")):
        return DatabaseIntegrityViolation(details=details)
    if _is_database_unavailable(error, chain, sqlstate):
        return DatabaseUnavailable(details=details)
    return DatabaseFailure(details=details)


def _exception_chain(error: BaseException) -> Iterator[object]:
    pending: list[object] = [error]
    seen: set[int] = set()
    while pending:
        cause = pending.pop(0)
        if id(cause) in seen:
            continue
        seen.add(id(cause))
        yield cause
        for attribute in ("orig", "__cause__", "__context__"):
            nested = getattr(cause, attribute, None)
            if nested is not None and id(nested) not in seen:
                pending.append(nested)


def _sqlstate(chain: tuple[object, ...]) -> str | None:
    for cause in chain:
        for attribute in ("sqlstate", "pgcode"):
            state = getattr(cause, attribute, None)
            if isinstance(state, str):
                return state
    return None


def _constraint_name(chain: tuple[object, ...]) -> str | None:
    for cause in chain:
        name = getattr(getattr(cause, "diag", None), "constraint_name", None)
        if isinstance(name, str):
            return name
    return None


def _is_database_unavailable(
    error: SQLAlchemyError, chain: tuple[object, ...], sqlstate: str | None
) -> bool:
    if isinstance(error, DBAPIError) and error.connection_invalidated:
        return True
    if sqlstate is not None and (
        sqlstate.startswith("08")
        or sqlstate in {"53300", "57P01", "57P02", "57P03", "57P04", "57P05"}
    ):
        return True
    availability_messages = (
        "connection is bad",
        "connection refused",
        "connection timed out",
        "server closed the connection",
        "connection is closed",
        "connection already closed",
        "timeout expired",
        "network is unreachable",
        "no route to host",
        "broken pipe",
        "could not translate host name",
        "nodename nor servname provided",
        "multiple connection attempts failed",
    )
    for cause in chain:
        if isinstance(
            cause,
            ConnectionError | TimeoutError | OSError | DisconnectionError | SQLAlchemyPoolTimeout,
        ):
            return True
        if isinstance(cause, PsycopgOperationalError):
            message = str(cause).casefold()
            if any(indicator in message for indicator in availability_messages):
                return True
    return False
