#!/bin/sh
set -eu

if [ "${DOPPLER_RUNTIME:-}" = local ]; then
  exec alembic upgrade head
fi

attempt=1
while [ "$attempt" -le 60 ]; do
  if python -c 'import os; from sqlalchemy import create_engine; engine = create_engine(os.environ["DATABASE_URL"], connect_args={"connect_timeout": 3}); connection = engine.connect(); connection.close(); engine.dispose()' >/dev/null 2>&1; then
    exec alembic upgrade head
  fi
  printf 'Waiting for the configured PostgreSQL database (%s/60).\n' "$attempt" >&2
  attempt=$((attempt + 1))
  sleep 2
done

printf 'PostgreSQL was not reachable after 120 seconds; migrations were not applied.\n' >&2
exit 1
