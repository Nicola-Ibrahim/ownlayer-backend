"""Synchronize local PostgreSQL roles before applying schema migrations."""

import os

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"{name} must be configured for local database access provisioning")
    return value


def provision() -> None:
    database_urls = [
        make_url(required(name))
        for name in (
            "DATABASE_URL",
            "WORKER_RUNTIME_DATABASE_URL",
            "OUTBOX_RELAY_DATABASE_URL",
            "DATABASE_MIGRATION_URL",
        )
    ]
    if any(url.drivername != "postgresql+psycopg" for url in database_urls):
        raise SystemExit("Database URLs must use postgresql+psycopg")
    if any(url.host != "postgres" or url.port not in (None, 5432) for url in database_urls):
        raise SystemExit("Local role provisioning requires the Compose postgres service URL")
    database_name = database_urls[0].database
    if not database_name or any(url.database != database_name for url in database_urls):
        raise SystemExit(
            "Backend, Worker, outbox relay, and migration URLs must target one database"
        )
    if database_name != required("POSTGRES_DB"):
        raise SystemExit("Database URLs must target the Compose POSTGRES_DB database")
    if any(not url.username or url.password is None for url in database_urls):
        raise SystemExit("Every database URL must include a role and password")

    roles = [url.username for url in database_urls if url.username is not None]
    passwords_in_urls = [url.password for url in database_urls if url.password is not None]
    if len(set(roles)) != len(roles):
        raise SystemExit("Backend, Worker, outbox relay, and migration roles must be distinct")
    role_settings = (
        "BACKEND_RUNTIME_DATABASE_ROLE",
        "WORKER_RUNTIME_DATABASE_ROLE",
        "OUTBOX_RELAY_DATABASE_ROLE",
    )
    if any(roles[index] != required(name) for index, name in enumerate(role_settings)):
        raise SystemExit("Runtime role settings must match their database URL usernames")

    password_settings = (
        "BACKEND_RUNTIME_DATABASE_PASSWORD",
        "WORKER_RUNTIME_DATABASE_PASSWORD",
        "OUTBOX_RELAY_DATABASE_PASSWORD",
        "DATABASE_MIGRATION_PASSWORD",
    )
    passwords = [required(name) for name in password_settings]
    if passwords_in_urls != passwords:
        raise SystemExit("Database URL passwords must match the configured role passwords")

    admin_user = required("POSTGRES_USER")
    if admin_user in roles:
        raise SystemExit(
            "Runtime and migration roles must be separate from the PostgreSQL administrator"
        )

    with (
        psycopg.connect(
            host="postgres",
            port=5432,
            dbname=database_name,
            user=admin_user,
            password=required("POSTGRES_PASSWORD"),
            autocommit=True,
        ) as connection,
        connection.cursor() as cursor,
    ):
        for role, password in zip(roles, passwords, strict=True):
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cursor.fetchone() is None:
                cursor.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
            cursor.execute(
                sql.SQL(
                    "ALTER ROLE {} WITH LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(role), sql.Literal(password))
            )

        identifiers = [sql.Identifier(role) for role in roles]
        migration_role = sql.Identifier(roles[-1])
        cursor.execute(
            sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(
                sql.Identifier(database_name)
            )
        )
        cursor.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}, {}, {}").format(
                sql.Identifier(database_name), *identifiers
            )
        )
        cursor.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(migration_role))
        cursor.execute(
            sql.SQL("REVOKE CREATE ON SCHEMA public FROM PUBLIC, {}, {}, {}").format(
                *identifiers[:3]
            )
        )
        cursor.execute(
            sql.SQL("GRANT USAGE ON SCHEMA public TO {}, {}, {}").format(*identifiers[:3])
        )
        cursor.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(migration_role))
        cursor.execute("SELECT schemaname, tablename FROM pg_tables WHERE schemaname = 'public'")
        for schema_name, table_name in cursor.fetchall():
            cursor.execute(
                sql.SQL("ALTER TABLE {}.{} OWNER TO {}").format(
                    sql.Identifier(schema_name), sql.Identifier(table_name), migration_role
                )
            )
        cursor.execute(
            "SELECT sequence_schema, sequence_name FROM information_schema.sequences "
            "WHERE sequence_schema = 'public'"
        )
        for schema_name, sequence_name in cursor.fetchall():
            cursor.execute(
                sql.SQL("ALTER SEQUENCE {}.{} OWNER TO {}").format(
                    sql.Identifier(schema_name), sql.Identifier(sequence_name), migration_role
                )
            )


if __name__ == "__main__":
    provision()
