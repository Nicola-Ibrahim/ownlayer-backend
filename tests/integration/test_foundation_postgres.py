"""PostgreSQL test helpers and schema migration verification."""

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from api.app import create_app
from backend_core.authorization.contracts import SessionCredentials
from backend_settings import BackendSettings
from conftest import migration_config, worker_migration_config
from migrations.metadata import registered_metadata
from shared.db.settings import DatabaseSettings

pytestmark = pytest.mark.postgres
PEPPER = "browser-test-pepper-" * 3
PRESERVED_BACKEND_WORKER_TABLES = frozenset(
    {
        "worker_image_build_executions",
        "worker_deployment_executions",
        "worker_resource_executions",
        "server_configuration_executions",
        "server_verification_executions",
        "terraform_executions",
    }
)


def _include_backend_object(obj, name, type_, reflected, compare_to):
    if type_ == "table" and reflected and name in PRESERVED_BACKEND_WORKER_TABLES:
        return False
    return True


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
        assert (
            compare_metadata(
                MigrationContext.configure(
                    connection, opts={"include_object": _include_backend_object}
                ),
                registered_metadata(),
            )
            == []
        )
        command.downgrade(config, "base")
        assert set(inspect(connection).get_table_names()) == {"alembic_version"}
        command.upgrade(config, "head")
        assert (
            compare_metadata(
                MigrationContext.configure(
                    connection, opts={"include_object": _include_backend_object}
                ),
                registered_metadata(),
            )
            == []
        )
        table_names = set(inspect(connection).get_table_names())
        assert "api_tokens" not in table_names
        assert not {"audit_events", "identity_activity", "resource_activity"} & table_names


def test_worker_migrations_roundtrip_and_metadata_match(postgres_engine):
    from shared.db.base import Base
    from worker.persistence.base import WorkerBase
    from worker.persistence.deployment_execution import DeploymentExecutionRow
    from worker.persistence.image_build_execution import ImageBuildExecutionRow
    from worker.persistence.resource_execution_models import ResourceExecutionRow
    from worker.persistence.server_configuration import ServerConfigurationExecutionRow
    from worker.persistence.server_verification import ServerVerificationExecutionRow
    from worker.persistence.terraform_execution import TerraformExecutionRow

    _ = (
        ImageBuildExecutionRow,
        DeploymentExecutionRow,
        ResourceExecutionRow,
        ServerConfigurationExecutionRow,
        ServerVerificationExecutionRow,
        TerraformExecutionRow,
    )

    backend_metadata_tables = set(registered_metadata().tables)
    worker_metadata_tables = set(WorkerBase.metadata.tables)
    assert "server_verification_executions" not in backend_metadata_tables
    assert backend_metadata_tables == set(Base.metadata.tables)
    assert worker_metadata_tables == {
        "outbox_messages",
        "worker_image_build_executions",
        "worker_deployment_executions",
        "worker_resource_executions",
        "server_configuration_executions",
        "server_verification_executions",
        "terraform_executions",
    }

    schema = None
    with postgres_engine.begin() as connection:
        original_schema = connection.scalar(text("SELECT current_schema()"))
        assert isinstance(original_schema, str)
        schema = f"{original_schema}_worker"
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        config = worker_migration_config(connection)
        try:
            command.upgrade(config, "20261230_02")
            created_at = datetime.now(UTC) - timedelta(minutes=5)
            connection.execute(
                text(
                    "INSERT INTO worker_resource_executions "
                    "(operation_id, resource_id, installation_id, generation, action, target_id, "
                    "specification, attempt, status, next_attempt_at, deadline_at, created_at) "
                    "VALUES (:operation_id, :resource_id, :installation_id, 1, 'provision', "
                    "'local', '{}'::jsonb, 0, 'pending', :next_attempt_at, :deadline_at, "
                    ":created_at)"
                ),
                {
                    "operation_id": uuid4(),
                    "resource_id": uuid4(),
                    "installation_id": uuid4(),
                    "next_attempt_at": datetime.now(UTC) + timedelta(minutes=1),
                    "deadline_at": datetime.now(UTC) + timedelta(minutes=10),
                    "created_at": created_at,
                },
            )
            command.upgrade(config, "head")
            backfilled_at, persisted_created_at = connection.execute(
                text("SELECT backend_next_attempt_at, created_at FROM worker_resource_executions")
            ).one()
            assert backfilled_at == persisted_created_at
            assert backfilled_at == created_at
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == ScriptDirectory.from_config(config).get_current_head()
            )
            assert (
                compare_metadata(MigrationContext.configure(connection), WorkerBase.metadata) == []
            )
            command.downgrade(config, "base")
            assert set(inspect(connection).get_table_names()) == {"alembic_version"}
            command.upgrade(config, "head")
            assert (
                compare_metadata(MigrationContext.configure(connection), WorkerBase.metadata) == []
            )
        finally:
            connection.execute(text(f'SET LOCAL search_path TO "{original_schema}"'))
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


def test_database_readiness_requires_current_migration(postgres_engine):
    with postgres_engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'unexpected'"))
    with client_for(postgres_engine) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["code"] == "schema_not_ready"
