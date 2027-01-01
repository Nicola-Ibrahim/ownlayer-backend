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
from sqlalchemy import (
    Column,
    MetaData,
    String,
    Table,
    create_engine,
    insert,
    inspect,
    select,
    text,
)
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from api.app import create_app
from backend_core.authorization.contracts import SessionCredentials
from backend_settings import BackendSettings
from conftest import migration_config
from migrations.metadata import registered_metadata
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
        assert (
            compare_metadata(
                MigrationContext.configure(connection, opts={"compare_server_default": True}),
                registered_metadata(),
            )
            == []
        )
        command.downgrade(config, "base")
        assert set(inspect(connection).get_table_names()) == {"alembic_version"}
        command.upgrade(config, "head")
        assert (
            compare_metadata(
                MigrationContext.configure(connection, opts={"compare_server_default": True}),
                registered_metadata(),
            )
            == []
        )
        table_names = set(inspect(connection).get_table_names())
        worker_tables = {
            "worker_image_build_executions",
            "worker_deployment_executions",
            "worker_resource_executions",
            "server_configuration_executions",
            "server_verification_executions",
            "terraform_executions",
        }
        assert worker_tables <= table_names
        assert "api_tokens" not in table_names
        assert not {"audit_events", "identity_activity", "resource_activity"} & table_names


def test_worker_database_cutover_preserves_execution_and_outbox_rows(postgres_engine):
    from migrations.metadata import registered_metadata
    from migrations.worker_cutover import copy_worker_database
    from worker.persistence.base import WorkerBase
    from worker.persistence.deployment_execution import DeploymentExecutionRow
    from worker.persistence.image_build_execution import ImageBuildExecutionRow
    from worker.persistence.resource_execution_models import ResourceExecutionRow
    from worker.persistence.server_configuration import ServerConfigurationExecutionRow
    from worker.persistence.server_verification import ServerVerificationExecutionRow
    from worker.persistence.terraform_execution import TerraformExecutionRow

    _ = (
        DeploymentExecutionRow,
        ImageBuildExecutionRow,
        ResourceExecutionRow,
        ServerConfigurationExecutionRow,
        ServerVerificationExecutionRow,
        TerraformExecutionRow,
    )
    source_schema = "worker_source_" + uuid4().hex
    now = datetime.now(UTC)
    deadline = now + timedelta(minutes=10)
    build_id, deployment_id, resource_operation_id = uuid4(), uuid4(), uuid4()
    configuration_id, verification_id, terraform_id = uuid4(), uuid4(), uuid4()
    rows = {
        "outbox_messages": {
            "id": uuid4(),
            "topic": "resource.operation.result.v1",
            "payload": {"operation_id": str(resource_operation_id), "outcome": "succeeded"},
            "status": "pending",
            "created_at": now,
            "available_at": now,
            "attempt_count": 2,
            "claim_token": None,
            "claim_expires_at": None,
            "published_at": None,
            "last_error_code": "temporary_failure",
        },
        "worker_image_build_executions": {
            "build_id": build_id,
            "generation": 3,
            "project_id": uuid4(),
            "expected_version": 8,
            "execution_strategy": "customer_github_actions",
            "attempt": 2,
            "status": "pending",
            "next_attempt_at": now,
            "started_at": now,
            "claim_token": None,
            "claim_expires_at": None,
            "failure_code": "previous_attempt_failed",
            "workflow_run_id": "123456",
            "workflow_dispatch_started": True,
            "cancellation_requested": False,
            "completed_at": None,
        },
        "worker_deployment_executions": {
            "deployment_id": deployment_id,
            "generation": 4,
            "expected_version": 9,
            "operation": "workflow",
            "project_id": uuid4(),
            "environment_id": None,
            "attempt": 1,
            "status": "pending",
            "next_attempt_at": now,
            "started_at": now,
            "provider_workflow_run_id": "654321",
            "claim_token": None,
            "claim_expires_at": None,
            "completed_at": None,
        },
        "worker_resource_executions": {
            "operation_id": resource_operation_id,
            "resource_id": uuid4(),
            "installation_id": uuid4(),
            "generation": 5,
            "action": "provision",
            "target_id": "aws-rds",
            "specification": {"kind": "database", "size": "small"},
            "provider_id": "provider-resource-55",
            "attempt": 2,
            "status": "pending",
            "backend_next_attempt_at": now,
            "next_attempt_at": now,
            "deadline_at": deadline,
            "claim_token": None,
            "claim_expires_at": None,
            "error_code": "provider_timeout",
            "provider_endpoint": None,
            "provider_absent": None,
            "created_at": now,
            "completed_at": None,
        },
        "server_configuration_executions": {
            "operation_id": configuration_id,
            "generation": 2,
            "expected_server_version": 7,
            "attempts": 2,
            "claim_token": None,
            "claim_expires_at": None,
            "next_attempt_at": now,
            "deadline_at": deadline,
            "status": "pending",
            "outcome": {"last_stage": "packages"},
            "created_at": now,
        },
        "server_verification_executions": {
            "operation_id": verification_id,
            "generation": 6,
            "expected_server_version": 11,
            "attempts": 3,
            "claim_token": None,
            "claim_expires_at": None,
            "next_attempt_at": now,
            "deadline_at": deadline,
            "status": "pending",
            "outcome": None,
            "error_code": "ssh_unavailable",
            "observations": {"ssh": "unavailable"},
            "created_at": now,
        },
        "terraform_executions": {
            "run_id": terraform_id,
            "generation": 7,
            "stage": "apply",
            "stack_revision": 12,
            "stack_version": 14,
            "connection_version": 3,
            "attempts": 2,
            "claim_token": None,
            "claim_expires_at": None,
            "next_attempt_at": now,
            "deadline_at": deadline,
            "status": "pending",
            "outcome": {"apply_id": "provider-apply-7"},
            "created_at": now,
        },
    }

    with postgres_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{source_schema}"'))
    source_engine = create_engine(
        postgres_engine.url,
        connect_args={"options": f"-csearch_path={source_schema}"},
        hide_parameters=True,
    )
    try:
        with source_engine.begin() as source:
            WorkerBase.metadata.create_all(source)
            source_version = Table(
                "alembic_version",
                MetaData(),
                Column("version_num", String(32), primary_key=True),
            )
            source_version.create(source)
            source.execute(insert(source_version).values(version_num="20261231_04"))
            for name, row in rows.items():
                source.execute(insert(WorkerBase.metadata.tables[name]).values(row))

        with postgres_engine.begin() as target:
            config = migration_config(target)
            config.attributes.update(
                worker_database_cutover_mode="copy",
                worker_database_cutover_quiesced=True,
                worker_database_cutover_url=postgres_engine.url.render_as_string(
                    hide_password=False
                ),
                worker_database_cutover_schema=source_schema,
            )
            command.downgrade(config, "20261231_delivery_worker_state")
            command.upgrade(config, "head")
            metadata = registered_metadata()
            for name, row in rows.items():
                table = metadata.tables[name]
                predicates = [table.c[key] == row[key] for key in table.primary_key.columns.keys()]
                stored = target.execute(select(table).where(*predicates)).mappings().one()
                assert dict(stored) == row

        with source_engine.connect() as source:
            assert source.scalar(text("SELECT count(*) FROM outbox_messages")) == 1

        resource_table = registered_metadata().tables["worker_resource_executions"]
        with postgres_engine.begin() as target:
            target.execute(
                resource_table.update()
                .where(resource_table.c.operation_id == resource_operation_id)
                .values(next_attempt_at=deadline)
            )
        with pytest.raises(RuntimeError, match="conflicting existing row"):
            with postgres_engine.begin() as target:
                copy_worker_database(
                    target,
                    source_url=postgres_engine.url.render_as_string(hide_password=False),
                    source_schema=source_schema,
                    metadata=registered_metadata(),
                )
        with postgres_engine.connect() as target:
            stored = target.execute(
                select(resource_table.c.next_attempt_at).where(
                    resource_table.c.operation_id == resource_operation_id
                )
            ).scalar_one()
            assert stored == deadline
    finally:
        source_engine.dispose()
        with postgres_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{source_schema}" CASCADE'))


def test_worker_role_can_publish_results_but_cannot_fabricate_backend_commands(postgres_engine):
    from migrations.permissions import apply_runtime_permissions
    from ownlayer_contracts.tasks import BUILD_RECOVERY_TASK

    backend_role = "backend_test_" + uuid4().hex
    worker_role = "worker_test_" + uuid4().hex
    relay_role = "relay_test_" + uuid4().hex
    result_id = uuid4()
    retry_id = uuid4()
    command_id = uuid4()
    with postgres_engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(f'CREATE ROLE "{backend_role}" NOLOGIN'))
            connection.execute(text(f'CREATE ROLE "{worker_role}" NOLOGIN'))
            connection.execute(text(f'CREATE ROLE "{relay_role}" NOLOGIN'))
            apply_runtime_permissions(
                connection,
                backend_role=backend_role,
                worker_role=worker_role,
                relay_role=relay_role,
            )
            assert connection.scalar(
                text("SELECT has_table_privilege(:role, 'alembic_version', 'SELECT')"),
                {"role": backend_role},
            )
            for role in (worker_role, relay_role):
                assert not any(
                    connection.execute(
                        text("SELECT has_table_privilege(:role, 'alembic_version', :privilege)"),
                        {"role": role, "privilege": privilege},
                    ).scalar_one()
                    for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE")
                )
                assert not connection.execute(
                    text("SELECT has_schema_privilege(:role, current_schema(), 'CREATE')"),
                    {"role": role},
                ).scalar_one()
            connection.execute(text(f'SET LOCAL ROLE "{worker_role}"'))
            assert connection.scalar(
                text("SELECT has_table_privilege(:role, 'environment_instances', 'SELECT')"),
                {"role": backend_role},
            )
            assert connection.scalar(
                text(
                    "SELECT has_column_privilege(:role, 'environment_instances', "
                    "'source_repository_id', 'SELECT')"
                ),
                {"role": worker_role},
            )
            assert connection.scalar(
                text(
                    "SELECT has_column_privilege(:role, 'connected_repositories', "
                    "'provider_repository_id', 'SELECT')"
                ),
                {"role": worker_role},
            )
            assert not connection.scalar(
                text("SELECT has_column_privilege(:role, 'users', 'password_hash', 'SELECT')"),
                {"role": worker_role},
            )
            assert not connection.scalar(
                text("SELECT has_table_privilege(:role, 'connected_repositories', 'SELECT')"),
                {"role": worker_role},
            )
            insert_outbox = text(
                "INSERT INTO outbox_messages "
                "(id, topic, payload, status, created_at, available_at, attempt_count) "
                "VALUES (CAST(:id AS uuid), :topic, CAST(:payload AS jsonb), "
                "'pending', now(), now(), 0)"
            )
            result = {
                "id": str(result_id),
                "topic": "server.verify.result.v1",
                "payload": '{"operation_id":"00000000-0000-0000-0000-000000000001"}',
            }
            connection.execute(insert_outbox, result)
            connection.execute(
                insert_outbox,
                {
                    "id": str(retry_id),
                    "topic": BUILD_RECOVERY_TASK,
                    "payload": '{"build_id":"00000000-0000-0000-0000-000000000001",'
                    '"generation":3,"attempt":2}',
                },
            )
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM outbox_messages WHERE id = :id"),
                    {"id": result_id},
                )
                == 1
            )
            with pytest.raises(DBAPIError):
                with connection.begin_nested():
                    connection.execute(
                        insert_outbox,
                        {
                            "id": str(command_id),
                            "topic": "server.verify.v2",
                            "payload": "{}",
                        },
                    )
            with pytest.raises(DBAPIError):
                with connection.begin_nested():
                    connection.execute(
                        text(
                            "UPDATE outbox_messages SET topic = 'server.verify.v2' WHERE id = :id"
                        ),
                        {"id": result_id},
                    )
            connection.execute(
                text("UPDATE outbox_messages SET status = 'publishing' WHERE id = :id"),
                {"id": result_id},
            )
            connection.execute(text(f'SET LOCAL ROLE "{backend_role}"'))
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM outbox_messages WHERE id = :id"),
                    {"id": result_id},
                )
                == 0
            )
            with pytest.raises(DBAPIError):
                with connection.begin_nested():
                    connection.execute(insert_outbox, result)
            connection.execute(
                insert_outbox,
                {
                    "id": str(command_id),
                    "topic": "server.verify.v2",
                    "payload": "{}",
                },
            )
            connection.execute(text(f'SET LOCAL ROLE "{worker_role}"'))
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM outbox_messages WHERE id = :id"),
                    {"id": command_id},
                )
                == 0
            )
            connection.execute(text(f'SET LOCAL ROLE "{relay_role}"'))
            connection.execute(
                text("UPDATE outbox_messages SET status = 'publishing' WHERE id = :id"),
                {"id": command_id},
            )
            with pytest.raises(DBAPIError):
                with connection.begin_nested():
                    connection.execute(insert_outbox, result)
            with pytest.raises(DBAPIError):
                with connection.begin_nested():
                    connection.execute(
                        text("UPDATE outbox_messages SET payload = '{}'::jsonb WHERE id = :id"),
                        {"id": command_id},
                    )
        finally:
            transaction.rollback()


def test_database_readiness_requires_current_migration(postgres_engine):
    with postgres_engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'unexpected'"))
    with client_for(postgres_engine) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["code"] == "schema_not_ready"
