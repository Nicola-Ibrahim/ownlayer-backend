#!/bin/sh
set -eu

case "${MIGRATION_WAIT_FOR_DATABASE:-true}" in
  false|0|no|off)
  alembic upgrade head
  python -m migrations.permissions
  exit 0
  ;;
  true|1|yes|on) ;;
  *)
    printf 'MIGRATION_WAIT_FOR_DATABASE must be true or false.\n' >&2
    exit 2
    ;;
esac

attempt=1
while [ "$attempt" -le 30 ]; do
  if python -c 'import os; from sqlalchemy import create_engine; engine = create_engine(os.environ["DATABASE_URL"], connect_args={"connect_timeout": 2}); connection = engine.connect(); connection.close(); engine.dispose()' >/dev/null 2>&1; then
    alembic upgrade head
    python -m migrations.permissions
    exit 0
  fi
  if [ "$attempt" -lt 30 ]; then
    printf 'Waiting for the configured PostgreSQL database (%s/30).\n' "$attempt" >&2
    sleep 2
  fi
  attempt=$((attempt + 1))
done

printf 'PostgreSQL was not reachable after up to 118 seconds; migrations were not applied.\n' >&2
exit 1
