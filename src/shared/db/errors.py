"""Safe database failures shared by the transaction and API boundaries."""

from collections.abc import Mapping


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
