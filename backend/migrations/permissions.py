"""Apply least-privilege runtime grants after the canonical migration runner."""

import os
import re

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from migrations.worker_cutover import _WORKER_TABLES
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
    worker_tables = set(_WORKER_TABLES)
    worker_execution_tables = worker_tables - {"outbox_messages"}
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

    backend_sequences: list[str] = []
    worker_sequences: list[str] = []
    for name in table_names:
        table = f"{quoted_schema}.{preparer.quote(name)}"
        connection.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM PUBLIC")
        connection.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM {quoted_worker}")
        connection.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM {quoted_relay}")
        connection.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM {quoted_backend}")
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
