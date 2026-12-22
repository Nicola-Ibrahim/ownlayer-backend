#!/bin/sh
set -eu

case "${WORKER_ROLE:-application}" in
    application) max_async_tasks=10 ;;
    provisioning) max_async_tasks=2 ;;
    *) printf 'Unsupported Worker role.\n' >&2; exit 2 ;;
esac

exec taskiq worker \
    --workers 1 \
    --max-async-tasks "$max_async_tasks" \
    --max-prefetch 0 \
    --ack-type when_saved \
    --wait-tasks-timeout 60 \
    --shutdown-timeout 60 \
    worker.runtime:broker
