#!/usr/bin/env bash
set -euo pipefail

: "${POSTGRES_USER:?Set the local administrator user from Doppler}"
: "${DATABASE_URL:?Set the Backend runtime database URL from Doppler}"
: "${WORKER_RUNTIME_DATABASE_URL:?Set the Worker runtime database URL from Doppler}"
: "${OUTBOX_RELAY_DATABASE_URL:?Set the outbox relay database URL from Doppler}"
: "${DATABASE_MIGRATION_URL:?Set the migration database URL from Doppler}"
: "${BACKEND_RUNTIME_DATABASE_PASSWORD:?Set the Backend runtime password from Doppler}"
: "${WORKER_RUNTIME_DATABASE_PASSWORD:?Set the Worker runtime password from Doppler}"
: "${OUTBOX_RELAY_DATABASE_PASSWORD:?Set the outbox relay runtime password from Doppler}"
: "${DATABASE_MIGRATION_PASSWORD:?Set the migration password from Doppler}"
: "${BACKEND_RUNTIME_DATABASE_ROLE:?Set the Backend runtime role from Doppler}"
: "${WORKER_RUNTIME_DATABASE_ROLE:?Set the Worker runtime role from Doppler}"
: "${OUTBOX_RELAY_DATABASE_ROLE:?Set the outbox relay runtime role from Doppler}"

database_identity="$(python3 - <<'PY'
import os
from urllib.parse import unquote, urlsplit

urls = [
    urlsplit(os.environ[name])
    for name in (
        "DATABASE_URL",
        "WORKER_RUNTIME_DATABASE_URL",
        "OUTBOX_RELAY_DATABASE_URL",
        "DATABASE_MIGRATION_URL",
    )
]
if any(url.scheme != "postgresql+psycopg" for url in urls):
    raise SystemExit("Database URLs must use postgresql+psycopg")
if any(url.hostname != "postgres" or url.port not in (None, 5432) for url in urls):
    raise SystemExit("Local role provisioning requires the Compose postgres service URL")
identities = {(url.hostname, url.port or 5432, unquote(url.path.lstrip("/"))) for url in urls}
if len(identities) != 1:
    raise SystemExit("Backend, Worker, outbox relay, and migration URLs must target one database")
if any(not url.path.strip("/") or not url.username for url in urls):
    raise SystemExit("Every database URL must include a database and role")
if len({unquote(url.username or "") for url in urls}) != 4:
    raise SystemExit("Backend, Worker, outbox relay, and migration roles must be distinct")
password_names = (
    "BACKEND_RUNTIME_DATABASE_PASSWORD",
    "WORKER_RUNTIME_DATABASE_PASSWORD",
    "OUTBOX_RELAY_DATABASE_PASSWORD",
    "DATABASE_MIGRATION_PASSWORD",
)
if any(
    unquote(url.password or "") != os.environ[password_name]
    for url, password_name in zip(urls, password_names, strict=True)
):
    raise SystemExit("Database URL passwords must match the configured role passwords")
print(unquote(urls[0].path.lstrip("/")), *(unquote(url.username or "") for url in urls))
PY
)"
read -r DATABASE_NAME BACKEND_ROLE WORKER_ROLE RELAY_ROLE MIGRATION_ROLE <<<"$database_identity"

if [[ "$BACKEND_ROLE" != "$BACKEND_RUNTIME_DATABASE_ROLE" || \
  "$WORKER_ROLE" != "$WORKER_RUNTIME_DATABASE_ROLE" || \
  "$RELAY_ROLE" != "$OUTBOX_RELAY_DATABASE_ROLE" ]]; then
  printf '%s\n' "Runtime role settings must match their database URL usernames" >&2
  exit 1
fi

if [[ "$BACKEND_ROLE" == "$POSTGRES_USER" || "$WORKER_ROLE" == "$POSTGRES_USER" || \
  "$RELAY_ROLE" == "$POSTGRES_USER" || "$MIGRATION_ROLE" == "$POSTGRES_USER" ]]; then
  printf '%s\n' "Runtime and migration roles must be separate from the PostgreSQL administrator" >&2
  exit 1
fi

export BACKEND_RUNTIME_DATABASE_PASSWORD WORKER_RUNTIME_DATABASE_PASSWORD \
  OUTBOX_RELAY_DATABASE_PASSWORD DATABASE_MIGRATION_PASSWORD
compose_project="${POSTGRES_COMPOSE_PROJECT:-ownlayer}"
postgres_container="$(docker ps \
  --filter "label=com.docker.compose.project=$compose_project" \
  --filter "label=com.docker.compose.service=postgres" \
  --format '{{.ID}}')"
if [[ -z "$postgres_container" || "$postgres_container" == *$'\n'* ]]; then
  printf '%s\n' "Expected exactly one running Compose PostgreSQL container" >&2
  exit 1
fi

docker exec -i \
  -e BACKEND_RUNTIME_DATABASE_PASSWORD \
  -e WORKER_RUNTIME_DATABASE_PASSWORD \
  -e OUTBOX_RELAY_DATABASE_PASSWORD \
  -e DATABASE_MIGRATION_PASSWORD \
  "$postgres_container" \
  psql --no-password --username="$POSTGRES_USER" \
  --dbname="$DATABASE_NAME" \
  --set=database_name="$DATABASE_NAME" \
  --set=backend_role="$BACKEND_ROLE" \
  --set=worker_role="$WORKER_ROLE" \
  --set=relay_role="$RELAY_ROLE" \
  --set=migration_role="$MIGRATION_ROLE" <<'SQL'
\getenv backend_password BACKEND_RUNTIME_DATABASE_PASSWORD
\getenv worker_password WORKER_RUNTIME_DATABASE_PASSWORD
\getenv relay_password OUTBOX_RELAY_DATABASE_PASSWORD
\getenv migration_password DATABASE_MIGRATION_PASSWORD
SELECT format('CREATE ROLE %I LOGIN', :'backend_role')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'backend_role')
\gexec
SELECT format('CREATE ROLE %I LOGIN', :'worker_role')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'worker_role')
\gexec
SELECT format('CREATE ROLE %I LOGIN', :'relay_role')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'relay_role')
\gexec
SELECT format('CREATE ROLE %I LOGIN', :'migration_role')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'migration_role')
\gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'backend_role', :'backend_password')
\gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'worker_role', :'worker_password')
\gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'relay_role', :'relay_password')
\gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'migration_role', :'migration_password')
\gexec
REVOKE CONNECT ON DATABASE :"database_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"database_name" TO :"backend_role", :"worker_role", :"relay_role", :"migration_role";
ALTER SCHEMA public OWNER TO :"migration_role";
REVOKE CREATE ON SCHEMA public FROM PUBLIC, :"backend_role", :"worker_role", :"relay_role";
GRANT USAGE ON SCHEMA public TO :"backend_role", :"worker_role", :"relay_role";
GRANT USAGE, CREATE ON SCHEMA public TO :"migration_role";
\o /dev/null
SELECT format('ALTER TABLE %I.%I OWNER TO %I', schemaname, tablename, :'migration_role')
FROM pg_tables WHERE schemaname = 'public'
\gexec
SELECT format('ALTER SEQUENCE %I.%I OWNER TO %I', sequence_schema, sequence_name, :'migration_role')
FROM information_schema.sequences WHERE sequence_schema = 'public'
\gexec
\o
SQL
unset BACKEND_RUNTIME_DATABASE_PASSWORD WORKER_RUNTIME_DATABASE_PASSWORD \
  OUTBOX_RELAY_DATABASE_PASSWORD DATABASE_MIGRATION_PASSWORD
