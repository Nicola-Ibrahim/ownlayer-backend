"""PostgreSQL test helpers and schema migration verification."""

import asyncio
from contextlib import contextmanager

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from conftest import migration_config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from api.app import create_app
from backend_settings import BackendSettings
from migrations.metadata import registered_metadata
from shared.authorization.credentials import SessionCredentials
from shared.db.settings import DatabaseSettings

pytestmark = pytest.mark.postgres
PEPPER = "browser-test-pepper-" * 3


def settings():
    return (
        BackendSettings(token_pepper=PEPPER),
        DatabaseSettings(database_url="postgresql+psycopg://localhost/devops_hub_test"),
    )


def async_engine_for(sync_engine) -> AsyncEngine:
    """Use each fixture's isolated schema and avoid pools crossing event loops."""
    with sync_engine.connect() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
    assert isinstance(schema, str) and schema.startswith("test_")
    return create_async_engine(
        sync_engine.url,
        connect_args={"options": f"-csearch_path={schema}"},
        poolclass=NullPool,
        hide_parameters=True,
        echo=False,
    )


@contextmanager
def client_for(sync_engine, config=None):
    database = async_engine_for(sync_engine)
    try:
        runtime = config or settings()
        with TestClient(
            create_app(
                runtime[0],
                database_settings=runtime[1],
                api_settings=runtime[2] if len(runtime) == 3 else None,
                engine=database,
            )
        ) as client:
            yield client
    finally:
        asyncio.run(database.dispose())


async def dispatch_browser(dispatch, credentials, session: SessionCredentials, message):
    credentials.identity = session
    result = await dispatch(message)
    if result.is_fail:
        raise result.failure.error
    return result.value


def test_migrations_roundtrip_and_metadata_match(postgres_engine):
    with postgres_engine.begin() as connection:
        config = migration_config(connection)
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
            ScriptDirectory.from_config(config).get_current_head()
        )
        assert compare_metadata(MigrationContext.configure(connection), registered_metadata()) == []
        command.downgrade(config, "base")
        assert set(inspect(connection).get_table_names()) == {"alembic_version"}
        command.upgrade(config, "head")
        assert compare_metadata(MigrationContext.configure(connection), registered_metadata()) == []
        table_names = set(inspect(connection).get_table_names())
        assert "api_tokens" not in table_names
        assert not {"audit_events", "identity_activity", "resource_activity"} & table_names


def test_database_readiness_requires_current_migration(postgres_engine):
    with postgres_engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'unexpected'"))
    with client_for(postgres_engine) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["code"] == "schema_not_ready"
