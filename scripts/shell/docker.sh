#!/usr/bin/env bash
# Local Docker guard and Compose lifecycle. Sourcing this file has no side effects.

require_local_docker() {
  local endpoint
  command -v docker >/dev/null 2>&1 || { fail 'Docker CLI is unavailable.'; return 1; }
  if [[ -n "${DOCKER_HOST:-}" && -z "${DOCKER_CONTEXT:-}" ]]; then
    endpoint="$DOCKER_HOST"
  else
    endpoint="$(docker context inspect --format '{{.Endpoints.docker.Host}}')" || {
      fail 'Could not resolve Docker context.'
      return 1
    }
  fi
  case "$endpoint" in
    unix://*) ;;
    *) fail 'This command is local-only; select a Unix-socket Docker context.'; return 1 ;;
  esac
  docker info >/dev/null 2>&1 || { fail 'Docker daemon is unavailable.'; return 1; }
}

compose_start_lock_acquire() {
  local lock_dir owner_pid attempt
  lock_dir="${TMPDIR:-/tmp}/ownlayer-compose-up.lock"
  for attempt in 1 2 3 4 5; do
    if mkdir "$lock_dir" 2>/dev/null; then
      printf '%s\n' "$$" >"$lock_dir/pid"
      COMPOSE_START_LOCK="$lock_dir"
      return 0
    fi
    if [[ ! -f "$lock_dir/pid" ]]; then
      sleep 0.1
      continue
    fi
    owner_pid="$(cat "$lock_dir/pid" 2>/dev/null || true)"
    if [[ "$owner_pid" =~ ^[0-9]+$ ]] && kill -0 "$owner_pid" 2>/dev/null; then
      fail 'Another `scripts/dev.sh up` is already starting this Compose project.'
      return 1
    fi
    rm -f "$lock_dir/pid"
    rmdir "$lock_dir" 2>/dev/null || true
  done
  fail 'Could not acquire the local Compose startup lock.'
  return 1
}

compose_start_lock_release() {
  [[ -n "${COMPOSE_START_LOCK:-}" ]] || return 0
  if [[ -f "$COMPOSE_START_LOCK/pid" ]] &&
    [[ "$(cat "$COMPOSE_START_LOCK/pid" 2>/dev/null || true)" == "$$" ]]; then
    rm -f "$COMPOSE_START_LOCK/pid"
    rmdir "$COMPOSE_START_LOCK" 2>/dev/null || true
  fi
  COMPOSE_START_LOCK=''
}

compose_command() {
  local api_image="$1" worker_image="$2" opa_image="$3" docker_socket_gid="$4"
  shift 4
  COMPOSE_DISABLE_ENV_FILE=true API_IMAGE="$api_image" WORKER_IMAGE="$worker_image" \
    OPA_IMAGE="$opa_image" DOCKER_SOCKET_GID="$docker_socket_gid" \
    docker compose --env-file /dev/null --file "$REPO_ROOT/compose.yaml" \
      --project-directory "$REPO_ROOT" --project-name "${DEVOPS_HUB_PROJECT:-devops-hub}" "$@"
}

local_compose() (
  local doppler_project api_image worker_image opa_image docker_socket_gid
  doppler_project="${DEVOPS_HUB_DOPPLER_PROJECT:-developers-hub}"
  api_image="${API_IMAGE:-ownlayer/api:local}"
  worker_image="${WORKER_IMAGE:-ownlayer/worker:local}"
  opa_image="${OPA_IMAGE:-ownlayer/opa:local}"
  docker_socket_gid="${DOCKER_SOCKET_GID:-0}"
  cd "$REPO_ROOT" || exit $?
  unset COMPOSE_FILE COMPOSE_PROFILES COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES
  command -v doppler >/dev/null 2>&1 || {
    fail 'Doppler CLI is unavailable. Install it and run `doppler login`.'
    exit 1
  }
  COMPOSE_DISABLE_ENV_FILE=true doppler run --project "$doppler_project" --config dev \
    --no-fallback -- env COMPOSE_DISABLE_ENV_FILE=true API_IMAGE="$api_image" \
      WORKER_IMAGE="$worker_image" OPA_IMAGE="$opa_image" \
      DOCKER_SOCKET_GID="$docker_socket_gid" docker compose --env-file /dev/null \
      --file "$REPO_ROOT/compose.yaml" --project-directory "$REPO_ROOT" \
      --project-name "${DEVOPS_HUB_PROJECT:-devops-hub}" "$@"
)

infrastructure_enabled() {
  local value
  value="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  case "$value" in true|1|yes|on|t|y) return 0 ;; *) return 1 ;; esac
}

require_role_service_tokens() {
  local with_infrastructure="$1" token_name
  local -a required_tokens=(
    DOPPLER_API_SERVICE_TOKEN
    DOPPLER_DATABASE_SERVICE_TOKEN
    DOPPLER_APPLICATION_WORKER_SERVICE_TOKEN
    DOPPLER_RELAY_SERVICE_TOKEN
    DOPPLER_SCHEDULER_SERVICE_TOKEN
  )
  [[ "$with_infrastructure" != true ]] || required_tokens+=(
    DOPPLER_PROVISIONING_WORKER_SERVICE_TOKEN
    DOPPLER_PROVISIONING_SCHEDULER_SERVICE_TOKEN
  )
  local missing=''
  for token_name in "${required_tokens[@]}"; do
    if [[ -z "${!token_name:-}" ]]; then
      [[ -z "$missing" ]] || missing+=', '
      missing+="$token_name"
    fi
  done
  [[ -z "$missing" ]] || {
    fail "Doppler dev config is missing role-scoped Service Tokens: ${missing}."
    return 1
  }
}

configured_docker_start() {
  local with_infrastructure="$1" with_local_docker="$2" build_images="$3"
  local api_image="$4" worker_image="$5" opa_image="$6" socket_gid="$7"
  local build_option=--build server_enabled terraform_enabled local_enabled
  if [[ "$with_infrastructure" != true ]]; then
    server_enabled="${BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED:-false}"
    terraform_enabled="${BACKEND_TERRAFORM_EXECUTION_ENABLED:-false}"
    if infrastructure_enabled "$server_enabled" || infrastructure_enabled "$terraform_enabled"; then
      fail 'Doppler enables customer infrastructure execution. Start with `scripts/dev.sh up --infrastructure`.'
      return 1
    fi
  fi
  local_enabled="${BACKEND_LOCAL_PROVIDER_ENABLED:-false}"
  if infrastructure_enabled "$local_enabled"; then
    if [[ "$with_local_docker" != true ]]; then
      fail 'Doppler enables local Docker provisioning. Start with `scripts/dev.sh up --local-docker`.'
      return 1
    fi
  elif [[ "$with_local_docker" == true ]]; then
    fail '`--local-docker` requires BACKEND_LOCAL_PROVIDER_ENABLED=true in Doppler.'
    return 1
  fi

  require_role_service_tokens "$with_infrastructure" || return 1
  require_local_docker || return 1
  [[ "$build_images" == true ]] || build_option=--no-build
  if [[ "$with_infrastructure" == true && "$with_local_docker" == true ]]; then
    compose_command "$api_image" "$worker_image" "$opa_image" "$socket_gid" \
      --profile infrastructure --profile local-docker up "$build_option" --scale worker=0
  elif [[ "$with_infrastructure" == true ]]; then
    compose_command "$api_image" "$worker_image" "$opa_image" "$socket_gid" \
      --profile infrastructure up "$build_option"
  elif [[ "$with_local_docker" == true ]]; then
    compose_command "$api_image" "$worker_image" "$opa_image" "$socket_gid" \
      --profile local-docker up "$build_option" --scale worker=0
  else
    compose_command "$api_image" "$worker_image" "$opa_image" "$socket_gid" up "$build_option"
  fi
}

docker_start() {
  local with_infrastructure=false with_local_docker=false build_images=true option
  while [[ $# -gt 0 ]]; do
    option="$1"; shift
    case "$option" in
      --infrastructure)
        [[ "$with_infrastructure" != true ]] || { fail 'up received --infrastructure twice' 2; return $?; }
        with_infrastructure=true
        ;;
      --local-docker)
        [[ "$with_local_docker" != true ]] || { fail 'up received --local-docker twice' 2; return $?; }
        with_local_docker=true
        ;;
      --no-build)
        [[ "$build_images" == true ]] || { fail 'up received --no-build twice' 2; return $?; }
        build_images=false
        ;;
      *) fail 'up accepts only --infrastructure, --local-docker and --no-build' 2; return $? ;;
    esac
  done
  command -v doppler >/dev/null 2>&1 || {
    fail 'Doppler CLI is unavailable. Install it and run `doppler login`.'
    return 1
  }
  compose_start_lock_acquire || return 1
  local result
  if COMPOSE_DISABLE_ENV_FILE=true doppler run \
    --project "${DEVOPS_HUB_DOPPLER_PROJECT:-developers-hub}" --config dev --no-fallback -- \
    bash "$REPO_ROOT/scripts/dev.sh" __configured-up \
      "$with_infrastructure" "$with_local_docker" "$build_images" \
      "${API_IMAGE:-ownlayer/api:local}" "${WORKER_IMAGE:-ownlayer/worker:local}" \
      "${OPA_IMAGE:-ownlayer/opa:local}" "${DOCKER_SOCKET_GID:-0}"; then
    result=0
  else
    result=$?
  fi
  compose_start_lock_release
  return "$result"
}

docker_cli() {
  local action="$1"; shift
  case "$action" in
    up) docker_start "$@" ;;
    down)
      [[ $# -eq 0 ]] || { fail 'down takes no options' 2; return $?; }
      require_local_docker && local_compose --profile infrastructure --profile local-docker down --remove-orphans || {
        fail 'Compose shutdown failed.'; return 1;
      } ;;
    status)
      [[ $# -eq 0 ]] || { fail 'status takes no options' 2; return $?; }
      require_local_docker && local_compose --profile infrastructure --profile local-docker ps || {
        fail 'Could not read Compose status.'; return 1;
      } ;;
    logs)
      [[ $# -eq 1 ]] || { fail 'logs requires exactly one allowlisted service' 2; return $?; }
      case "$1" in api|worker|local-docker-worker|scheduler|outbox-relay|provisioning-worker|provisioning-scheduler|migrate|opa|postgres|redis) ;; *) fail "service is not allowlisted: $1" 2; return $? ;; esac
      require_local_docker && local_compose --profile infrastructure --profile local-docker logs --follow "$1" || {
        fail 'Could not read service logs.'; return 1;
      } ;;
  esac
}

docker_menu() {
  local choice selected index
  local -a services=(
    api worker local-docker-worker scheduler outbox-relay provisioning-worker
    provisioning-scheduler migrate opa postgres redis
  )
  while true; do
    menu_choose 'Local Docker' \
      'Start full platform' \
      'Start with local Docker provisioning' \
      'Start with customer infrastructure' \
      'Stop services' \
      'Service status' \
      'Follow service logs'
    choice="$MENU_CHOICE"
    case "$choice" in
      quit|back) return 0 ;;
      1) menu_run docker_start ;;
      2) menu_run docker_start --local-docker ;;
      3) menu_run docker_start --infrastructure ;;
      4) menu_run docker_cli down ;;
      5) menu_run docker_cli status ;;
      6)
        menu_choose 'Choose a service' "${services[@]}"
        selected="$MENU_CHOICE"
        case "$selected" in
          quit) return 0 ;;
          back) continue ;;
          *) index=$((selected - 1)); menu_run docker_cli logs "${services[$index]}" ;;
        esac ;;
    esac
  done
}
