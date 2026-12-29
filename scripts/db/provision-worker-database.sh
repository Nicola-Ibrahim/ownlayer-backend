#!/usr/bin/env bash
set -euo pipefail

: "${POSTGRES_DB:?Set the local administrator database from Doppler}"
: "${POSTGRES_USER:?Set the local administrator user from Doppler}"
: "${POSTGRES_PASSWORD:?Set the local administrator password from Doppler}"
: "${WORKER_DATABASE_NAME:?Set the Worker logical database name}"
: "${WORKER_DATABASE_USER:?Set the Worker runtime role}"
: "${WORKER_DATABASE_PASSWORD:?Set the Worker runtime password}"
: "${WORKER_MIGRATION_USER:?Set the Worker migration role}"
: "${WORKER_MIGRATION_PASSWORD:?Set the Worker migration password}"

export PGPASSWORD="${POSTGRES_PASSWORD}"
psql --no-password --host="${POSTGRES_HOST:-127.0.0.1}" \
  --port="${POSTGRES_HOST_PORT:-5432}" --username="${POSTGRES_USER}" \
  --dbname="${POSTGRES_DB}" \
  --set=worker_db="${WORKER_DATABASE_NAME}" \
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
SELECT format('CREATE DATABASE %I OWNER %I', :'worker_db', :'migration_role')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'worker_db')
\gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'worker_db', :'runtime_role')
\gexec
\o
SQL

psql --no-password --host="${POSTGRES_HOST:-127.0.0.1}" \
  --port="${POSTGRES_HOST_PORT:-5432}" --username="${POSTGRES_USER}" \
  --dbname="${WORKER_DATABASE_NAME}" \
  --set=runtime_role="${WORKER_DATABASE_USER}" \
  --set=migration_role="${WORKER_MIGRATION_USER}" <<'SQL'
GRANT USAGE ON SCHEMA public TO :"runtime_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"runtime_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"runtime_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"migration_role" IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"runtime_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"migration_role" IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO :"runtime_role";
SQL
unset PGPASSWORD
