#!/usr/bin/env bash
set -euo pipefail

: "${POSTGRES_DB:?Set the local administrator database from Doppler}"
: "${POSTGRES_USER:?Set the local administrator user from Doppler}"
: "${POSTGRES_PASSWORD:?Set the local administrator password from Doppler}"
: "${DATABASE_URL:?Set the Backend runtime database URL from Doppler}"
: "${WORKER_DATABASE_NAME:?Set the Worker logical database name}"
: "${WORKER_DATABASE_USER:?Set the Worker runtime role}"
: "${WORKER_DATABASE_PASSWORD:?Set the Worker runtime password}"
: "${WORKER_MIGRATION_USER:?Set the Worker migration role}"
: "${WORKER_MIGRATION_PASSWORD:?Set the Worker migration password}"

read -r BACKEND_DATABASE_NAME BACKEND_DATABASE_USER < <(
  python3 -c 'import os; from urllib.parse import unquote, urlsplit; url = urlsplit(os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)); print(unquote(url.path.lstrip("/")), unquote(url.username or ""))'
)
: "${BACKEND_DATABASE_NAME:?DATABASE_URL must contain a Backend database name}"
: "${BACKEND_DATABASE_USER:?DATABASE_URL must contain a Backend runtime role}"

if [[ "${WORKER_DATABASE_NAME}" == "${BACKEND_DATABASE_NAME}" ]]; then
  printf '%s\n' "Worker and Backend must use different logical databases" >&2
  exit 1
fi
if [[ "${WORKER_DATABASE_NAME}" == "${POSTGRES_DB}" ]]; then
  printf '%s\n' "Worker database must not reuse the PostgreSQL bootstrap database" >&2
  exit 1
fi
if [[ "${WORKER_DATABASE_USER}" == "${WORKER_MIGRATION_USER}" ]]; then
  printf '%s\n' "Worker runtime and migration roles must be different" >&2
  exit 1
fi
for worker_role in "${WORKER_DATABASE_USER}" "${WORKER_MIGRATION_USER}"; do
  if [[ "${worker_role}" == "${BACKEND_DATABASE_USER}" ]] || \
    [[ "${worker_role}" == "${POSTGRES_USER}" ]]; then
    printf '%s\n' \
      "Worker roles must be separate from Backend and PostgreSQL administrator roles" >&2
    exit 1
  fi
done

export PGPASSWORD="${POSTGRES_PASSWORD}"
psql --no-password --host="${POSTGRES_HOST:-127.0.0.1}" \
  --port="${POSTGRES_HOST_PORT:-5432}" --username="${POSTGRES_USER}" \
  --dbname="${POSTGRES_DB}" \
  --set=worker_db="${WORKER_DATABASE_NAME}" \
  --set=backend_db="${BACKEND_DATABASE_NAME}" \
  --set=backend_runtime_role="${BACKEND_DATABASE_USER}" \
  --set=admin_role="${POSTGRES_USER}" \
  --set=runtime_role="${WORKER_DATABASE_USER}" \
  --set=runtime_password="${WORKER_DATABASE_PASSWORD}" \
  --set=migration_role="${WORKER_MIGRATION_USER}" \
  --set=migration_password="${WORKER_MIGRATION_PASSWORD}" <<'SQL'
\o /dev/null
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'migration_role', :'migration_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'migration_role')
\gexec
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'runtime_role', :'runtime_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'runtime_role')
\gexec
ALTER ROLE :"runtime_role"
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE :"migration_role"
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
SELECT format('CREATE DATABASE %I OWNER %I', :'worker_db', :'migration_role')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'worker_db')
\gexec
SELECT format('ALTER DATABASE %I OWNER TO %I', :'worker_db', :'migration_role')\gexec
REVOKE CONNECT ON DATABASE :"worker_db" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"worker_db" TO :"runtime_role", :"migration_role";
REVOKE CONNECT ON DATABASE :"backend_db" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"backend_db" TO :"backend_runtime_role", :"admin_role";
REVOKE CONNECT ON DATABASE :"backend_db" FROM :"runtime_role";
REVOKE CONNECT ON DATABASE :"backend_db" FROM :"migration_role";
\o
SQL

psql --no-password --host="${POSTGRES_HOST:-127.0.0.1}" \
  --port="${POSTGRES_HOST_PORT:-5432}" --username="${POSTGRES_USER}" \
  --dbname="${WORKER_DATABASE_NAME}" \
  --set=runtime_role="${WORKER_DATABASE_USER}" \
  --set=migration_role="${WORKER_MIGRATION_USER}" <<'SQL'
GRANT USAGE ON SCHEMA public TO :"runtime_role";
GRANT USAGE, CREATE ON SCHEMA public TO :"migration_role";
REVOKE CREATE ON SCHEMA public FROM PUBLIC, :"runtime_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"runtime_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"runtime_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"migration_role" IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"runtime_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"migration_role" IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO :"runtime_role";
SQL
unset PGPASSWORD
