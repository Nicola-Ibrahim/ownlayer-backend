#!/usr/bin/env bash
# Shared local Docker guard; no Docker call occurs when sourced.
require_doppler_login() {
  command -v doppler >/dev/null 2>&1 || {
    printf 'Error: Doppler CLI is unavailable. Install it and run `doppler login`.\n' >&2
    return 1
  }

  # Service tokens are valid for noninteractive runs; local developers use the
  # CLI token created by `doppler login`.
  [[ -n "${DOPPLER_TOKEN:-}" ]] && return 0
  doppler me >/dev/null 2>&1 && return 0

  if [[ ! -t 0 ]]; then
    printf 'Error: Doppler login is required. Run `doppler login`, then retry.\n' >&2
    return 1
  fi

  printf 'Doppler login is required. Starting the Doppler login flow...\n' >&2
  doppler login || return 1
  doppler me >/dev/null 2>&1 || {
    printf 'Error: Doppler login did not provide an authenticated token.\n' >&2
    return 1
  }
}

require_doppler_dev_setup() {
  local project config expected_project
  expected_project="${DEVOPS_HUB_DOPPLER_PROJECT:-developers-hub}"
  project="$(doppler configure get project --plain 2>/dev/null || true)"
  config="$(doppler configure get config --plain 2>/dev/null || true)"
  [[ "$project" == "$expected_project" && "$config" == dev ]] && return 0
  if [[ ! -t 0 ]]; then
    printf 'Error: This repository must use Doppler project `%s` with config `dev`. Run `doppler setup --project %s --config dev` from the repository root, then retry.\n' \
      "$expected_project" "$expected_project" >&2
    return 1
  fi
  printf 'Connecting this repository to Doppler project `%s` with config `dev`...\n' "$expected_project" >&2
  doppler setup --project "$expected_project" --config dev --no-interactive || return 1
  project="$(doppler configure get project --plain 2>/dev/null || true)"
  config="$(doppler configure get config --plain 2>/dev/null || true)"
  [[ "$project" == "$expected_project" && "$config" == dev ]] || {
    printf 'Error: Doppler setup did not select project `%s` and config `dev`.\n' "$expected_project" >&2
    return 1
  }
}

require_doppler_ready() (
  cd "$REPO_ROOT" || return 1
  require_doppler_login && require_doppler_dev_setup
)

require_local_docker() {
  local endpoint
  command -v docker >/dev/null 2>&1 || { printf 'Error: Docker CLI is unavailable.\n' >&2; return 1; }
  if [[ -n "${DOCKER_HOST:-}" && -z "${DOCKER_CONTEXT:-}" ]]; then
    endpoint="$DOCKER_HOST"
  else
    endpoint="$(docker context inspect --format '{{.Endpoints.docker.Host}}')" || { printf 'Error: Could not resolve Docker context.\n' >&2; return 1; }
  fi
  case "$endpoint" in
    unix://*) ;;
    *) printf 'Error: This command is local-only; select a Unix-socket Docker context.\n' >&2; return 1 ;;
  esac
  docker info >/dev/null 2>&1 || { printf 'Error: Docker daemon is unavailable.\n' >&2; return 1; }
}

local_compose() (
  cd "$REPO_ROOT"
  unset COMPOSE_FILE COMPOSE_PROFILES COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES
  require_doppler_ready || exit $?
  COMPOSE_DISABLE_ENV_FILE=true doppler run --config dev --preserve-env=false -- \
    env API_IMAGE=ownlayer/api:local \
      WORKER_IMAGE=ownlayer/worker:local \
      INFRASTRUCTURE_WORKER_IMAGE=ownlayer/infrastructure-worker:local \
      docker compose --env-file /dev/null --file "$REPO_ROOT/compose.yaml" \
      --project-directory "$REPO_ROOT" --project-name "${DEVOPS_HUB_PROJECT:-devops-hub}" "$@"
)
