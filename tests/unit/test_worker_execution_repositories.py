"""Worker execution repository contract checks."""

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

from sqlalchemy.dialects import postgresql

from worker.persistence import source_preparation as source_preparation_repository


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def begin(self):
        return _Transaction()


def test_source_preparation_recovery_only_rearms_active_deadline_expirations(monkeypatch):
    session = _Session()
    session.execute = AsyncMock(return_value=[])
    repository = source_preparation_repository.SQLAlchemySourcePreparationExecutionRepository(
        sessions=lambda: session
    )
    now = datetime.now(UTC)
    monkeypatch.setattr(source_preparation_repository, "database_now", AsyncMock(return_value=now))

    asyncio.run(repository.recoverable())

    statement = session.execute.await_args.args[0]
    compiled = str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert (
        "source_preparations.status IN ('pending', 'running') AND "
        "source_preparations.deadline_at <= "
    ) in compiled
