"""Apply least-privilege runtime grants after the canonical migration runner."""

import os
import re

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from migrations.worker_metadata import WORKER_TABLE_NAMES
from shared.messaging.routes import BACKEND_OUTBOX_TOPICS, WORKER_OUTBOX_TOPICS

_OUTBOX_MUTABLE_COLUMNS = (
    "status",
    "available_at",
    "attempt_count",
    "claim_token",
    "claim_expires_at",
    "published_at",
    "last_error_code",
)

_WORKER_CONTEXT_READ_COLUMNS: dict[str, tuple[str, ...]] = {
    "customer_vps_verifications": (
        "id",
        "organization_id",
        "server_id",
        "dispatch_generation",
        "expected_server_version",
        "status",
        "deadline_at",
    ),
    "customer_vps_configurations": (
        "id",
        "organization_id",
        "server_id",
        "dispatch_generation",
        "expected_server_version",
        "deployment_public_key",
        "status",
        "deadline_at",
        "created_at",
    ),
    "customer_vps": (
        "id",
        "organization_id",
        "version",
        "status",
        "hostname",
        "port",
        "username",
        "host_key_fingerprint",
        "credential_ciphertext",
        "credential_key_id",
    ),
    "terraform_runs": (
        "id",
        "organization_id",
        "stack_id",
        "dispatch_generation",
        "stack_revision",
        "deadline_at",
        "status",
        "plan_digest",
        "plan_storage_key",
        "approved_by",
    ),
    "terraform_stacks": (
        "id",
        "organization_id",
        "connection_id",
        "name",
        "blueprint",
        "blueprint_version",
        "configuration",
        "status",
        "revision",
        "version",
        "active_run_id",
    ),
    "customer_aws_connections": (
        "id",
        "organization_id",
        "role_arn",
        "external_id",
        "region",
        "state_bucket",
        "state_key_prefix",
        "status",
        "version",
    ),
    "operations": (
        "id",
        "resource_id",
        "resource_generation",
        "action",
        "status",
        "attempts",
        "next_attempt_at",
        "deadline_at",
    ),
    "resources": (
        "id",
        "environment_id",
        "project_id",
        "template_id",
        "target_id",
        "size_id",
        "status",
        "desired_state",
        "generation",
        "installation_id",
        "provider_id",
        "configuration",
        "expires_at",
    ),
    "resource_secrets": ("resource_id", "key_id", "ciphertext"),
    "environment_instances": (
        "id",
        "project_id",
        "definition_id",
        "source_repository_id",
        "pull_request_number",
        "database_version",
        "status",
    ),
    "environment_instance_deployments": (
        "project_id",
        "environment_id",
        "deployment_id",
        "ready",
        "cleanup_pending",
    ),
    "environment_instance_resources": (
        "project_id",
        "environment_id",
        "resource_id",
        "ready",
        "cleanup_pending",
    ),
    "private_repository_creations": (
        "id",
        "project_id",
        "connector_id",
        "installation_id",
        "account_login",
        "github_user_id",
        "github_user_login",
        "name",
        "description",
        "status",
    ),
    "source_imports": (
        "id",
        "project_id",
        "connector_id",
        "installation_id",
        "account_login",
        "github_user_id",
        "github_user_login",
        "archive_sha256",
        "repository_name",
        "description",
        "exclude_paths",
        "approved_warning_paths",
        "status",
    ),
    "source_import_archives": ("import_id", "content"),
    "source_preparations": (
        "id",
        "project_id",
        "repository_id",
        "requested_ref",
        "status",
        "generation",
        "next_attempt_at",
        "deadline_at",
        "application_module",
        "dependency_manifest_path",
        "inspection",
    ),
    "platform_connectors": (
        "id",
        "project_id",
        "provider",
        "account_login",
        "installation_id",
        "github_user_id",
        "github_user_login",
        "connected",
    ),
    "connected_repositories": (
        "id",
        "project_id",
        "connector_id",
        "provider",
        "provider_repository_id",
        "slug",
        "default_branch",
        "connected",
    ),
    "project_environments": (
        "id",
        "project_id",
        "name",
        "lifetime",
        "customer_server_id",
        "domain",
    ),
    "project_onboardings": (
        "project_id",
        "organization_id",
        "stage",
        "revision",
        "blueprint_id",
        "blueprint_version",
        "parameters",
        "service_id",
        "source_preparation_id",
        "source_commit_sha",
        "configuration_head_commit_sha",
        "production_reviewer_ids",
        "development_environment_id",
        "production_environment_id",
        "development_server_id",
        "production_server_id",
        "configuration_head_commit_sha",
    ),
    "services": (
        "id",
        "project_id",
        "repository_id",
        "configuration_revision",
        "specification",
    ),
    "builds": (
        "id",
        "project_id",
        "repository_id",
        "generation",
        "version",
        "attempts",
        "status",
        "source_commit_sha",
        "configuration_digest",
        "architecture",
        "dockerfile_path",
        "build_context",
        "target_id",
        "execution_strategy",
        "service_id",
        "service_configuration_revision",
        "service_configuration",
        "started_at",
        "completed_at",
    ),
    "deployments": (
        "id",
        "project_id",
        "environment_id",
        "project_environment_id",
        "repository_id",
        "build_id",
        "target_id",
        "artifact",
        "specification",
        "status",
        "generation",
        "version",
        "attempts",
        "endpoint_url",
        "routing_reference",
        "execution_strategy",
    ),
}


def apply_runtime_permissions(
    connection: Connection,
    *,
    backend_role: str,
    worker_role: str,
    relay_role: str,
) -> None:
    """Grant Backend business tables and Worker execution tables independently."""
    for role in (backend_role, worker_role, relay_role):
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]{0,62}", role) is None:
            raise ValueError("Runtime database role name is invalid")
    if len({backend_role, worker_role, relay_role}) != 3:
        raise ValueError("Backend, Worker, and outbox relay runtime roles must be distinct")

    schema = connection.scalar(sa.text("SELECT current_schema()"))
    if not isinstance(schema, str):
        raise RuntimeError("The migration connection has no active schema")
    preparer = connection.dialect.identifier_preparer
    quoted_schema = preparer.quote(schema)
    quoted_backend = preparer.quote(backend_role)
    quoted_worker = preparer.quote(worker_role)
    quoted_relay = preparer.quote(relay_role)
    worker_execution_tables = WORKER_TABLE_NAMES
    worker_tables = worker_execution_tables | {"outbox_messages"}
    table_names = tuple(
        connection.scalars(
            sa.text(
                "SELECT tablename FROM pg_tables WHERE schemaname = :schema ORDER BY tablename"
            ),
            {"schema": schema},
        )
    )
    if not worker_tables <= set(table_names):
        missing = ", ".join(sorted(worker_tables - set(table_names)))
        raise RuntimeError(f"Canonical Worker tables are missing after migration: {missing}")
    missing_context_tables = _WORKER_CONTEXT_READ_COLUMNS.keys() - set(table_names)
    if missing_context_tables:
        missing = ", ".join(sorted(missing_context_tables))
        raise RuntimeError(
            f"Canonical Worker context tables are missing after migration: {missing}"
        )

    backend_sequences: list[str] = []
    worker_sequences: list[str] = []
    for name in table_names:
        table = f"{quoted_schema}.{preparer.quote(name)}"
        connection.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM PUBLIC")
        connection.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM {quoted_worker}")
        connection.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM {quoted_relay}")
        connection.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM {quoted_backend}")
        if name in _WORKER_CONTEXT_READ_COLUMNS:
            columns = tuple(
                connection.scalars(
                    sa.text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :schema AND table_name = :table"
                    ),
                    {"schema": schema, "table": name},
                )
            )
            if columns:
                quoted_columns = ", ".join(preparer.quote(column) for column in columns)
                connection.exec_driver_sql(
                    f"REVOKE SELECT ({quoted_columns}) ON TABLE {table} FROM {quoted_worker}"
                )
        if name == "alembic_version":
            connection.exec_driver_sql(f"GRANT SELECT ON TABLE {table} TO {quoted_backend}")
            continue
        if name == "outbox_messages":
            connection.exec_driver_sql(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            connection.exec_driver_sql(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            for role in ("backend", "worker", "relay"):
                connection.exec_driver_sql(f"DROP POLICY IF EXISTS outbox_{role}_select ON {table}")
                connection.exec_driver_sql(f"DROP POLICY IF EXISTS outbox_{role}_insert ON {table}")
                connection.exec_driver_sql(f"DROP POLICY IF EXISTS outbox_{role}_update ON {table}")
            backend_topics = ", ".join(
                str(
                    sa.literal(topic).compile(
                        dialect=connection.dialect,
                        compile_kwargs={"literal_binds": True},
                    )
                )
                for topic in sorted(BACKEND_OUTBOX_TOPICS)
            )
            worker_topics = ", ".join(
                str(
                    sa.literal(topic).compile(
                        dialect=connection.dialect,
                        compile_kwargs={"literal_binds": True},
                    )
                )
                for topic in sorted(WORKER_OUTBOX_TOPICS)
            )
            for role, quoted_role in (
                ("backend", quoted_backend),
                ("worker", quoted_worker),
                ("relay", quoted_relay),
            ):
                topic_list = backend_topics if role == "backend" else worker_topics
                using_check = "true" if role == "relay" else f"topic IN ({topic_list})"
                connection.exec_driver_sql(
                    f"CREATE POLICY outbox_{role}_select ON {table} "
                    f"FOR SELECT TO {quoted_role} USING ({using_check})"
                )
                if role != "relay":
                    connection.exec_driver_sql(
                        f"CREATE POLICY outbox_{role}_insert ON {table} "
                        f"FOR INSERT TO {quoted_role} WITH CHECK (topic IN ({topic_list}))"
                    )
                update_check = using_check
                connection.exec_driver_sql(
                    f"CREATE POLICY outbox_{role}_update ON {table} "
                    f"FOR UPDATE TO {quoted_role} USING ({update_check}) "
                    f"WITH CHECK ({update_check})"
                )
                grants = "SELECT" if role == "relay" else "SELECT, INSERT"
                connection.exec_driver_sql(f"GRANT {grants} ON TABLE {table} TO {quoted_role}")
                columns = ", ".join(preparer.quote(column) for column in _OUTBOX_MUTABLE_COLUMNS)
                connection.exec_driver_sql(
                    f"GRANT UPDATE ({columns}) ON TABLE {table} TO {quoted_role}"
                )
        elif name in worker_execution_tables:
            connection.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} TO {quoted_worker}"
            )
        elif name in _WORKER_CONTEXT_READ_COLUMNS:
            connection.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} TO {quoted_backend}"
            )
            columns = ", ".join(
                preparer.quote(column) for column in _WORKER_CONTEXT_READ_COLUMNS[name]
            )
            connection.exec_driver_sql(
                f"GRANT SELECT ({columns}) ON TABLE {table} TO {quoted_worker}"
            )
        else:
            connection.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} TO {quoted_backend}"
            )

        sequence_names = tuple(
            connection.scalars(
                sa.text(
                    "SELECT sequence.relname "
                    "FROM pg_class AS sequence "
                    "JOIN pg_depend AS dependency ON dependency.objid = sequence.oid "
                    "JOIN pg_class AS table_row ON table_row.oid = dependency.refobjid "
                    "JOIN pg_namespace AS namespace ON namespace.oid = sequence.relnamespace "
                    "WHERE namespace.nspname = :schema "
                    "AND table_row.relname = :table "
                    "AND sequence.relkind = 'S' "
                    "AND dependency.deptype IN ('a', 'i')"
                ),
                {"schema": schema, "table": name},
            )
        )
        if name in worker_execution_tables:
            worker_sequences.extend(sequence_names)
        if name not in worker_execution_tables:
            backend_sequences.extend(sequence_names)

    for sequence_name in set(backend_sequences + worker_sequences):
        sequence = f"{quoted_schema}.{preparer.quote(sequence_name)}"
        connection.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON SEQUENCE {sequence} FROM PUBLIC")
        connection.exec_driver_sql(
            f"REVOKE ALL PRIVILEGES ON SEQUENCE {sequence} FROM {quoted_backend}"
        )
        connection.exec_driver_sql(
            f"REVOKE ALL PRIVILEGES ON SEQUENCE {sequence} FROM {quoted_worker}"
        )
    if backend_sequences:
        sequences = ", ".join(
            f"{quoted_schema}.{preparer.quote(name)}" for name in sorted(set(backend_sequences))
        )
        connection.exec_driver_sql(
            f"GRANT USAGE, SELECT, UPDATE ON SEQUENCE {sequences} TO {quoted_backend}"
        )
    if worker_sequences:
        sequences = ", ".join(
            f"{quoted_schema}.{preparer.quote(name)}" for name in sorted(set(worker_sequences))
        )
        connection.exec_driver_sql(
            f"GRANT USAGE, SELECT, UPDATE ON SEQUENCE {sequences} TO {quoted_worker}"
        )

    connection.exec_driver_sql(
        f"REVOKE CREATE ON SCHEMA {quoted_schema} "
        f"FROM PUBLIC, {quoted_backend}, {quoted_worker}, {quoted_relay}"
    )
    connection.exec_driver_sql(
        f"GRANT USAGE ON SCHEMA {quoted_schema} "
        f"TO {quoted_backend}, {quoted_worker}, {quoted_relay}"
    )


def main() -> None:
    database_url = os.environ.get("DATABASE_URL")
    backend_role = os.environ.get("BACKEND_RUNTIME_DATABASE_ROLE")
    worker_role = os.environ.get("WORKER_RUNTIME_DATABASE_ROLE")
    relay_role = os.environ.get("OUTBOX_RELAY_DATABASE_ROLE")
    if not database_url or not backend_role or not worker_role or not relay_role:
        raise RuntimeError("Migration URL and all runtime database role names are required")
    engine = sa.create_engine(database_url, hide_parameters=True)
    try:
        with engine.begin() as connection:
            apply_runtime_permissions(
                connection,
                backend_role=backend_role,
                worker_role=worker_role,
                relay_role=relay_role,
            )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
