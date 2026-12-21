#!/usr/bin/env bash
# Exercise the image-based Compose stack with process-provided values.
set -euo pipefail
[[ $# -eq 0 ]] || { echo 'Usage: scripts/smoke_stack.sh' >&2; exit 2; }
unset COMPOSE_FILE COMPOSE_PROFILES COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES
# The repository .env contains the local callback URL but deliberately omits
# OAuth credentials. Keep this infrastructure-only smoke stack independent of
# GitHub authorization while leaving runtime validation strict.
export BACKEND_GITHUB_CALLBACK_URL=

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
workspace="$(mktemp -d)"
chmod 700 "$workspace"
project="devops-hub-smoke-$(basename "$workspace" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
compose=(
  docker compose
  --project-name "$project"
  --file "$root/compose.yaml"
  --project-directory "$root"
  --profile local-services
  --profile local-workers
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
test "$("${compose[@]}" ps --services --status running | sort)" = $'api\ninfrastructure-scheduler\ninfrastructure-worker\nopa\noutbox-relay\npostgres\nredis\ntask-scheduler\ntask-worker'
endpoint="$("${compose[@]}" port api 8000)"
curl --fail --silent --show-error "http://$endpoint/health/ready" >/dev/null
curl --fail --silent --show-error "http://$endpoint/health/authorization" >/dev/null
for attempt in $(seq 1 60); do
  if "${compose[@]}" logs --no-color outbox-relay >"$workspace/relay.log" 2>/dev/null \
      && grep -q 'Outbox relay started' "$workspace/relay.log"; then
    printf 'Portable stack passed readiness, authorization and independent outbox relay startup.\n'
    exit 0
  fi
  sleep 1
done
echo 'Independent outbox relay did not start.' >&2
"${compose[@]}" logs --no-color outbox-relay task-scheduler task-worker >&2
exit 1
