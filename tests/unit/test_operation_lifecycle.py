import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from dishka import Provider, Scope, provide
from psycopg import OperationalError as PsycopgOperationalError
from sqlalchemy.exc import (
    DBAPIError,
    IntegrityError,
    OperationalError,
    SQLAlchemyError,
)
from sqlalchemy.exc import (
    TimeoutError as SQLAlchemyPoolTimeout,
)
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    create_async_engine,
)
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.pool import NullPool

from api.app import create_app
from api.composition import make_api_container
from backend_settings import BackendSettings
from identity.application.interfaces.sessions import SessionRepository
from identity.contracts import IdentityFacade
from identity.infra.persistence.repositories.sessions import SQLAlchemySessionRepository
from shared.db.errors import (
    DatabaseCheckViolation,
    DatabaseConcurrencyConflict,
    DatabaseFailure,
    DatabaseForeignKeyViolation,
    DatabaseIntegrityViolation,
    DatabaseUnavailable,
    DatabaseUniqueViolation,
)
from shared.db.settings import DatabaseSettings
from shared.db.unit_of_work import SQLAlchemyUnitOfWork

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class FakeSession:
    def __init__(
        self,
        *,
        fail_commit: BaseException | None = None,
        fail_rollback: BaseException | None = None,
    ) -> None:
        self.events: list[str] = []
        self.fail_commit = fail_commit
        self.fail_rollback = fail_rollback

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *args: object) -> None:
        self.events.append("close")
        return None

    def begin(self) -> "FakeTransaction":
        return FakeTransaction(self)


class FakeTransaction:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    async def __aenter__(self) -> "FakeTransaction":
        self.session.events.append("begin")
        return self

    async def __aexit__(self, exception_type, exception, traceback) -> bool:
        if exception is not None:
            self.session.events.append("rollback")
            if self.session.fail_rollback:
                raise self.session.fail_rollback
            return False
        self.session.events.append("commit")
        if self.session.fail_commit:
            self.session.events.append("rollback")
            if self.session.fail_rollback:
                try:
                    raise self.session.fail_rollback
                except BaseException as cleanup_error:
                    raise self.session.fail_commit from cleanup_error
            raise self.session.fail_commit
        return False


def settings() -> tuple[BackendSettings, DatabaseSettings]:
    return (
        BackendSettings(token_pepper="synthetic-unit-test-pepper-000000000000"),
        DatabaseSettings(database_url="postgresql+psycopg://localhost:1/devops_hub_test"),
    )


def configured_app(*, engine=None, container=None):
    backend_settings, database_settings = settings()
    return create_app(
        backend_settings,
        database_settings=database_settings,
        engine=engine,
        container=container,
    )


def test_uow_commits_and_returns_action_value_without_owning_session_cleanup():
    session = FakeSession()
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))
    events = []

    async def action():
        events.append("action")
        return "domain-result"

    assert asyncio.run(unit.run(action)) == "domain-result"
    assert events == ["action"]
    assert session.events == ["begin", "commit"]


@pytest.mark.parametrize("failure_point", ["action", "commit"])
def test_uow_rolls_back_on_operation_failures(failure_point):
    session = FakeSession(
        fail_commit=RuntimeError("commit failed") if failure_point == "commit" else None
    )
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        if failure_point == "action":
            raise ValueError("action failed")
        return "result"

    with pytest.raises(ValueError if failure_point != "commit" else RuntimeError):
        asyncio.run(unit.run(action))
    assert session.events[-1:] == ["rollback"]


def test_uow_classifies_unexpected_sqlalchemy_failure_and_preserves_commit_error():
    failure = SQLAlchemyError("database detail")
    session = FakeSession(
        fail_commit=failure,
        fail_rollback=RuntimeError("rollback detail"),
    )
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        return "result"

    with pytest.raises(DatabaseFailure) as caught:
        asyncio.run(unit.run(action))
    assert caught.value.code == "database_failure"
    assert caught.value.__cause__ is failure
    assert not hasattr(failure, "__notes__")
    assert "database detail" not in str(caught.value)
    assert session.events == ["begin", "commit", "rollback"]


def test_uow_classifies_invalidated_connection_as_unavailable():
    failure = DBAPIError("INSERT", {}, RuntimeError("database detail"), connection_invalidated=True)
    session = FakeSession(fail_commit=failure)
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        return "result"

    with pytest.raises(DatabaseUnavailable) as caught:
        asyncio.run(unit.run(action))
    assert caught.value.code == "database_unavailable"
    assert "database detail" not in str(caught.value)
    assert session.events == ["begin", "commit", "rollback"]


@pytest.mark.parametrize(
    ("sqlstate", "expected_type"),
    [
        ("23505", DatabaseUniqueViolation),
        ("23503", DatabaseForeignKeyViolation),
        ("23514", DatabaseCheckViolation),
        ("23502", DatabaseIntegrityViolation),
        ("40001", DatabaseConcurrencyConflict),
        ("40P01", DatabaseConcurrencyConflict),
        ("55P03", DatabaseConcurrencyConflict),
    ],
)
def test_uow_uses_postgres_sqlstate_and_constraint_metadata(sqlstate, expected_type):
    original = SimpleNamespace(
        sqlstate=sqlstate,
        diag=SimpleNamespace(constraint_name="uq_example"),
    )
    error = IntegrityError("INSERT", {}, original)
    session = FakeSession(fail_commit=error)
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        return "result"

    with pytest.raises(expected_type) as caught:
        asyncio.run(unit.run(action))
    assert caught.value.details == {"sqlstate": sqlstate, "constraint": "uq_example"}
    assert session.events == ["begin", "commit", "rollback"]


def test_uow_checks_concurrency_sqlstate_before_operational_error_availability():
    original = SimpleNamespace(sqlstate="40001", diag=SimpleNamespace(constraint_name=None))
    error = OperationalError("SELECT 1", {}, original)
    session = FakeSession(fail_commit=error)
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        return "result"

    with pytest.raises(DatabaseConcurrencyConflict) as caught:
        asyncio.run(unit.run(action))
    assert caught.value.details == {"sqlstate": "40001"}
    assert session.events == ["begin", "commit", "rollback"]


def test_uow_classifies_optimistic_version_conflicts_as_concurrency_errors():
    failure = StaleDataError("stale version")
    session = FakeSession(fail_commit=failure)
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        return "result"

    with pytest.raises(DatabaseConcurrencyConflict) as caught:
        asyncio.run(unit.run(action))
    assert caught.value.code == "database_concurrency_conflict"
    assert caught.value.__cause__ is failure


@pytest.mark.parametrize("sqlstate", ["08006", "53300", "57P03", "57P04", "57P05"])
def test_uow_classifies_postgres_connection_and_server_unavailable_states(sqlstate):
    original = SimpleNamespace(sqlstate=sqlstate, diag=SimpleNamespace(constraint_name=None))
    error = OperationalError("SELECT 1", {}, original)
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, FakeSession(fail_commit=error)))

    async def action():
        return "result"

    with pytest.raises(DatabaseUnavailable) as caught:
        asyncio.run(unit.run(action))
    assert caught.value.details == {"sqlstate": sqlstate}


@pytest.mark.parametrize(
    "failure",
    [
        SQLAlchemyPoolTimeout("connection pool is exhausted"),
        OperationalError("SELECT 1", {}, PsycopgOperationalError("connection timed out")),
    ],
)
def test_uow_classifies_connection_acquisition_failures_as_unavailable(failure):
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, FakeSession(fail_commit=failure)))

    async def action():
        return "result"

    with pytest.raises(DatabaseUnavailable):
        asyncio.run(unit.run(action))


def test_uow_does_not_classify_unconfirmed_operational_error_as_unavailable():
    error = OperationalError("SELECT 1", {}, RuntimeError("driver operation failed"))
    session = FakeSession(fail_commit=error)
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        return "result"

    with pytest.raises(DatabaseFailure) as caught:
        asyncio.run(unit.run(action))
    assert caught.value.details == {}
    assert session.events == ["begin", "commit", "rollback"]


def test_uow_classifies_driver_connection_error_as_unavailable():
    original = PsycopgOperationalError("connection refused")
    error = OperationalError("SELECT 1", {}, original)
    session = FakeSession(fail_commit=error)
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        return "result"

    with pytest.raises(DatabaseUnavailable):
        asyncio.run(unit.run(action))


def test_uow_does_not_classify_non_connection_driver_operational_error_as_unavailable():
    error = OperationalError(
        "SELECT 1", {}, PsycopgOperationalError("operation rejected by the database")
    )
    session = FakeSession(fail_commit=error)
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        return "result"

    with pytest.raises(DatabaseFailure) as caught:
        asyncio.run(unit.run(action))
    assert caught.value.code == "database_failure"


def test_uow_preserves_original_action_error_when_transaction_rollback_fails():
    session = FakeSession(fail_rollback=RuntimeError("cleanup failure"))
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        raise ValueError("original action failure")

    with pytest.raises(ValueError, match="original action failure") as caught:
        asyncio.run(unit.run(action))
    assert caught.value.__notes__ == [
        "Database rollback failed; the original failure was preserved."
    ]
    assert session.events == ["begin", "rollback"]


def test_uow_preserves_primary_application_error_when_rollback_fails():
    session = FakeSession(fail_rollback=RuntimeError("rollback detail"))
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        raise ValueError("application failure")

    with pytest.raises(ValueError, match="application failure") as caught:
        asyncio.run(unit.run(action))
    assert caught.value.__notes__ == [
        "Database rollback failed; the original failure was preserved."
    ]
    assert session.events == ["begin", "rollback"]


def test_uow_rolls_back_on_cancellation():
    session = FakeSession()
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(unit.run(action))
    assert session.events == ["begin", "rollback"]


def test_uow_does_not_own_session_cleanup_after_commit():
    session = FakeSession()
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def action():
        return "committed result"

    assert asyncio.run(unit.run(action)) == "committed result"
    assert session.events == ["begin", "commit"]


def test_uow_is_single_use_after_success_and_rejects_concurrent_reuse():
    session = FakeSession()
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))
    first_path = Path("first")
    second_path = Path("second")
    calls: list[Path] = []

    async def action():
        calls.append(first_path)
        return "first result"

    asyncio.run(unit.run(action))
    before = list(session.events)

    async def second_run():
        async def second_action():
            calls.append(second_path)
            return "second result"

        with pytest.raises(RuntimeError):
            await unit.run(second_action)

    asyncio.run(second_run())
    assert calls == [first_path]
    assert session.events == before


def test_uow_rejects_concurrent_reuse_while_first_operation_is_active():
    session = FakeSession()
    unit = SQLAlchemyUnitOfWork(cast(AsyncSession, session))

    async def run_both():
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def first_action():
            calls.append("first")
            entered.set()
            await release.wait()
            return "first result"

        first = asyncio.create_task(unit.run(first_action))
        await entered.wait()

        async def second_action():
            calls.append("second")
            return "second result"

        with pytest.raises(RuntimeError, match="one operation"):
            await unit.run(second_action)
        assert calls == ["first"]
        assert session.events == ["begin"]
        release.set()
        assert await first == "first result"
        assert session.events == ["begin", "commit"]

    asyncio.run(run_both())


@pytest.mark.parametrize("scope_kind", ["same", "concurrent"])
def test_container_scopes_bind_fresh_sessions_and_ready_identity_query(scope_kind):
    engine = create_async_engine(
        "postgresql+psycopg://localhost:1/devops_hub_test", poolclass=NullPool
    )
    sessions: list[FakeSession] = []

    class SessionOverride(Provider):
        @provide(scope=Scope.ACTION, provides=AsyncSession, override=True)
        async def session(self):
            result = FakeSession()
            sessions.append(result)
            async with result:
                yield cast(AsyncSession, result)

    container = make_api_container(*settings(), engine=engine, overrides=(SessionOverride(),))

    async def resolve_request():
        async with container() as scope:
            module = await scope.get(IdentityFacade)
            assert callable(module.query)
            async with scope(scope=Scope.ACTION) as action:
                from shared.application.interfaces.unit_of_work import UnitOfWork

                unit = await action.get(UnitOfWork)
                repository = await action.get(SessionRepository)
                assert isinstance(repository, SQLAlchemySessionRepository)
                assert repository._session is unit._session
                session = unit._session
            assert sessions[-1].events == ["close"]
            return session

    async def run():
        if scope_kind == "same":
            first = await resolve_request()
            second = await resolve_request()
            assert first is not second
        else:
            first, second = await asyncio.gather(resolve_request(), resolve_request())
            assert first is not second
        await container.close()
        await engine.dispose()

    asyncio.run(run())
    assert len(sessions) == 2


@pytest.mark.parametrize("ownership", ["host", "caller_engine", "caller_container"])
def test_http_lifespan_disposes_only_host_owned_database(monkeypatch, ownership):
    from httpx import ASGITransport, AsyncClient

    disposed = []
    original = AsyncEngine.dispose

    async def observe(engine, *args, **kwargs):
        disposed.append(engine)
        await original(engine, *args, **kwargs)

    monkeypatch.setattr(AsyncEngine, "dispose", observe)

    async def exercise():
        _, database_settings = settings()
        engine = create_async_engine(
            database_settings.database_url.get_secret_value(), poolclass=NullPool
        )
        container = None
        if ownership == "caller_container":
            container = make_api_container(*settings())
            await container.get(AsyncEngine)
            app = configured_app(container=container)
        elif ownership == "caller_engine":
            app = configured_app(engine=engine)
        else:
            app = configured_app()
        # Keep caller/app cleanup on the same event loop; TestClient loop shutdown
        # finalizes async generators and cannot model a still-running caller owner.
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
                assert (await client.get("/api/v1/me/profile")).status_code == 401
        if ownership == "host":
            assert len(disposed) == 1 and disposed[0] is not engine
        else:
            assert disposed == []
        if container is not None:
            await container.close()
            assert len(disposed) == 1 and disposed[0] is not engine
        await engine.dispose()
        assert disposed[-1] is engine

    asyncio.run(exercise())
