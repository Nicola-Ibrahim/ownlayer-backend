#!/usr/bin/env bash
# Exercise the image-based Compose stack with process-provided values.
set -euo pipefail
[[ $# -eq 0 ]] || { echo 'Usage: scripts/smoke_stack.sh' >&2; exit 2; }
unset COMPOSE_FILE COMPOSE_PROFILES COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES
# Keep this infrastructure-only smoke stack independent of any developer .env
# file or GitHub authorization while leaving runtime validation strict.
export BACKEND_GITHUB_CALLBACK_URL=
# PostgreSQL and Redis are only accessed on the private Compose network. Let
# Docker choose host ports so this isolated stack cannot collide with a local
# development instance or another service.
export POSTGRES_HOST_PORT=0
export TASKIQ_REDIS_HOST_PORT=0

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
workspace="$(mktemp -d)"
chmod 700 "$workspace"
project="devops-hub-smoke-$(basename "$workspace" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
compose=(
  docker compose
  --project-name "$project"
  --env-file /dev/null
  --file "$root/compose.yaml"
  --project-directory "$root"
  --profile infrastructure
)
cleanup() {
  "${compose[@]}" down --volumes --remove-orphans || true
  rm -r -- "$workspace"
}
trap cleanup EXIT

# Use an ephemeral loopback port to avoid colliding with a developer stack.
export API_PORT="$(python3 - <<'PY'
import socket

with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
PY
)"
"${compose[@]}" up --wait --wait-timeout 180 --build
# The one-shot migration must exit successfully; all long-running services must
# remain running after Compose has waited for their health checks.
test "$("${compose[@]}" ps --services --status running | sort)" = $'api\ninfrastructure-scheduler\ninfrastructure-worker\nopa\noutbox-relay\npostgres\nredis\nscheduler\nworker'
endpoint="$("${compose[@]}" port api 8000)"
curl --fail --silent --show-error "http://$endpoint/health/ready" >/dev/null
curl --fail --silent --show-error "http://$endpoint/health/authorization" >/dev/null
printf 'Portable stack passed readiness, authorization and independent outbox relay startup.\n'
