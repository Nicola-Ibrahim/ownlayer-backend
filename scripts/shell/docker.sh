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
  local project lock_path project_key owner owner_pid owner_start current_start attempt
  project="${DEVOPS_HUB_PROJECT:-devops-hub}"
  project_key="${project//[^[:alnum:]_-]/_}"
  lock_path="${TMPDIR:-/tmp}/ownlayer-compose-up-${project_key}.lock"
  current_start="$(ps -p "$$" -o lstart= 2>/dev/null | tr -s ' ' | sed 's/^ //;s/ $//' || true)"
  owner="$$:$current_start"
  for attempt in 1 2 3 4 5; do
    if ln -s "$owner" "$lock_path" 2>/dev/null; then
      COMPOSE_START_LOCK="$lock_path"
      COMPOSE_START_OWNER="$owner"
      return 0
    fi
    if [[ ! -L "$lock_path" ]]; then
      sleep 0.1
      continue
    fi
    owner="$(readlink "$lock_path" 2>/dev/null || true)"
    owner_pid="${owner%%:*}"
    owner_start="${owner#*:}"
    if [[ "$owner_pid" =~ ^[0-9]+$ ]] && [[ "$owner_start" != "$owner" ]] &&
      kill -0 "$owner_pid" 2>/dev/null; then
      current_start="$(ps -p "$owner_pid" -o lstart= 2>/dev/null | tr -s ' ' | sed 's/^ //;s/ $//' || true)"
      if [[ -z "$owner_start" || -z "$current_start" || "$current_start" == "$owner_start" ]]; then
        fail 'Another `scripts/dev.sh up` is already starting this Compose project.'
        return 1
      fi
    fi
    if [[ "$(readlink "$lock_path" 2>/dev/null || true)" == "$owner" ]]; then
      rm -f "$lock_path"
    fi
  done
  fail 'Could not acquire the local Compose startup lock.'
  return 1
}

compose_start_lock_release() {
  [[ -n "${COMPOSE_START_LOCK:-}" ]] || return 0
  if [[ -L "$COMPOSE_START_LOCK" ]] &&
    [[ "$(readlink "$COMPOSE_START_LOCK" 2>/dev/null || true)" == "$COMPOSE_START_OWNER" ]]; then
    rm -f "$COMPOSE_START_LOCK"
  fi
  COMPOSE_START_LOCK=''
  COMPOSE_START_OWNER=''
}

compose_command() {
  local api_image="$1" worker_image="$2" opa_image="$3" docker_socket_gid="$4" doppler_scope="$5"
  local -a command
  shift 5
  command=(docker compose --env-file /dev/null --file "$REPO_ROOT/compose.yaml"
    --project-directory "$REPO_ROOT" --project-name "${DEVOPS_HUB_PROJECT:-devops-hub}")
  if [[ "$doppler_scope" == true ]]; then
    command=(env COMPOSE_DISABLE_ENV_FILE=true doppler run
      --project "${DEVOPS_HUB_DOPPLER_PROJECT:-developers-hub}" --config dev --no-fallback --
      env COMPOSE_DISABLE_ENV_FILE=true API_IMAGE="$api_image" WORKER_IMAGE="$worker_image"
      OPA_IMAGE="$opa_image" DOCKER_SOCKET_GID="$docker_socket_gid" "${command[@]}")
  else
    command=(env COMPOSE_DISABLE_ENV_FILE=true API_IMAGE="$api_image" WORKER_IMAGE="$worker_image"
      OPA_IMAGE="$opa_image" DOCKER_SOCKET_GID="$docker_socket_gid" "${command[@]}")
  fi
  "${command[@]}" "$@"
}

local_compose() (
  local api_image worker_image opa_image docker_socket_gid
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
  compose_command "$api_image" "$worker_image" "$opa_image" "$docker_socket_gid" true "$@"
)

infrastructure_enabled() {
  local value
  value="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  case "$value" in true|1|yes|on|t|y) return 0 ;; *) return 1 ;; esac
}

normalize_feature_flag() {
  local value
  value="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  case "$value" in
    true|1|yes|on|t|y) printf 'true\n' ;;
    false|0|no|off|f|n|'') printf 'false\n' ;;
    *) return 1 ;;
  esac
}

read_role_feature_flags() {
  local token="$1" role="$2" result
  result="$(DOPPLER_TOKEN="$token" doppler run --no-fallback -- \
    env -u DOPPLER_TOKEN sh -c '
      printf "%s|%s|%s\n" \
        "${BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED:-false}" \
        "${BACKEND_TERRAFORM_EXECUTION_ENABLED:-false}" \
        "${BACKEND_LOCAL_PROVIDER_ENABLED:-false}"
    ')" || {
    fail "Could not read feature settings from the ${role} Doppler configuration."
    return 1
  }
  [[ "$result" == *'|'*'|'* && "$result" != *$'\n'* ]] || {
    fail "The ${role} Doppler configuration did not return valid feature settings."
    return 1
  }
  printf '%s\n' "$result"
}

require_matching_feature_flag() {
  local expected="$1" actual="$2" setting="$3" role="$4"
  expected="$(normalize_feature_flag "$expected")" || {
    fail "${setting} has an invalid value in the host dev configuration."
    return 1
  }
  actual="$(normalize_feature_flag "$actual")" || {
    fail "${setting} has an invalid value in the ${role} Doppler configuration."
    return 1
  }
  [[ "$expected" == "$actual" ]] || {
    fail "${setting} differs between the host and ${role} Doppler configurations."
    return 1
  }
}

validate_role_feature_flags() {
  local infrastructure="$1" api_server api_terraform api_local worker_server worker_terraform worker_local
  local api_flags application_flags provisioning_flags
  api_flags="$(read_role_feature_flags "$DOPPLER_API_SERVICE_TOKEN" API)" || return 1
  IFS='|' read -r api_server api_terraform api_local <<< "$api_flags"
  require_matching_feature_flag "${BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED:-false}" \
    "$api_server" BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED API || return 1
  require_matching_feature_flag "${BACKEND_TERRAFORM_EXECUTION_ENABLED:-false}" \
    "$api_terraform" BACKEND_TERRAFORM_EXECUTION_ENABLED API || return 1
  require_matching_feature_flag "${BACKEND_LOCAL_PROVIDER_ENABLED:-false}" \
    "$api_local" BACKEND_LOCAL_PROVIDER_ENABLED API || return 1

  application_flags="$(read_role_feature_flags "$DOPPLER_APPLICATION_WORKER_SERVICE_TOKEN" \
    'application worker')" || return 1
  IFS='|' read -r worker_server worker_terraform worker_local <<< "$application_flags"
  [[ -n "$worker_local" ]] || { fail 'Application worker feature settings are incomplete.'; return 1; }
  require_matching_feature_flag false "$worker_server" \
    BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED 'application worker' || return 1
  require_matching_feature_flag false "$worker_terraform" \
    BACKEND_TERRAFORM_EXECUTION_ENABLED 'application worker' || return 1
  require_matching_feature_flag "$api_local" "$worker_local" \
    BACKEND_LOCAL_PROVIDER_ENABLED 'application worker' || return 1

  if [[ "$infrastructure" == true ]]; then
    provisioning_flags="$(read_role_feature_flags "$DOPPLER_PROVISIONING_WORKER_SERVICE_TOKEN" \
      'provisioning worker')" || return 1
    IFS='|' read -r worker_server worker_terraform worker_local <<< "$provisioning_flags"
    [[ -n "$worker_local" ]] || { fail 'Provisioning worker feature settings are incomplete.'; return 1; }
    require_matching_feature_flag "$api_server" "$worker_server" \
      BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED 'provisioning worker' || return 1
    require_matching_feature_flag "$api_terraform" "$worker_terraform" \
      BACKEND_TERRAFORM_EXECUTION_ENABLED 'provisioning worker' || return 1
  fi
}

docker_project_containers() {
  docker ps -aq --filter "label=com.docker.compose.project=${DEVOPS_HUB_PROJECT:-devops-hub}" "$@"
}

docker_project_down() {
  local containers running_containers networks
  containers="$(docker_project_containers)" || return $?
  running_containers="$(docker ps -q \
    --filter "label=com.docker.compose.project=${DEVOPS_HUB_PROJECT:-devops-hub}")" || return $?
  if [[ -n "$running_containers" ]]; then
    docker stop --time 60 $running_containers >/dev/null || return $?
  fi
  if [[ -n "$containers" ]]; then
    docker rm $containers >/dev/null || return $?
  fi
  networks="$(docker network ls -q --filter "label=com.docker.compose.project=${DEVOPS_HUB_PROJECT:-devops-hub}")" || return $?
  if [[ -n "$networks" ]]; then
    docker network rm $networks >/dev/null || return $?
  fi
}

docker_project_status() {
  local project
  project="${DEVOPS_HUB_PROJECT:-devops-hub}"
  docker ps -a --filter "label=com.docker.compose.project=${project}" \
    --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
}

docker_service_logs() {
  local service="$1" containers container
  containers="$(docker_project_containers --filter "label=com.docker.compose.service=${service}")" || return $?
  [[ -n "$containers" ]] || { fail "No local Compose container exists for service '$service'."; return 1; }
  for container in $containers; do
    docker logs --follow "$container" &
  done
  wait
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
  require_role_service_tokens "$with_infrastructure" || return 1
  validate_role_feature_flags "$with_infrastructure" || return 1
  server_enabled="${BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED:-false}"
  terraform_enabled="${BACKEND_TERRAFORM_EXECUTION_ENABLED:-false}"
  if [[ "$with_infrastructure" != true ]] &&
    { infrastructure_enabled "$server_enabled" || infrastructure_enabled "$terraform_enabled"; }; then
    fail 'Doppler enables customer infrastructure execution. Start with `scripts/dev.sh up --infrastructure`.'
    return 1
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

  [[ "$build_images" == true ]] || build_option=--no-build
  if [[ "$with_infrastructure" == true && "$with_local_docker" == true ]]; then
    compose_command "$api_image" "$worker_image" "$opa_image" "$socket_gid" \
      false --profile infrastructure --profile local-docker up "$build_option" --scale worker=0
  elif [[ "$with_infrastructure" == true ]]; then
    compose_command "$api_image" "$worker_image" "$opa_image" "$socket_gid" \
      false --profile infrastructure up "$build_option"
  elif [[ "$with_local_docker" == true ]]; then
    compose_command "$api_image" "$worker_image" "$opa_image" "$socket_gid" \
      false --profile local-docker up "$build_option" --scale worker=0
  else
    compose_command "$api_image" "$worker_image" "$opa_image" "$socket_gid" false up "$build_option"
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
  require_local_docker || return 1
  command -v doppler >/dev/null 2>&1 || {
    fail 'Doppler CLI is unavailable. Install it and run `doppler login`.'
    return 1
  }
  trap 'compose_start_lock_release' EXIT
  trap 'compose_start_lock_release; exit 130' INT
  trap 'compose_start_lock_release; exit 143' TERM
  if ! compose_start_lock_acquire; then
    trap - EXIT INT TERM
    return 1
  fi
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
  trap - EXIT INT TERM
  return "$result"
}

docker_cli() {
  local action="$1"; shift
  case "$action" in
    up) docker_start "$@" ;;
    down)
      [[ $# -eq 0 ]] || { fail 'down takes no options' 2; return $?; }
      require_local_docker && docker_project_down || {
        fail 'Compose shutdown failed.'; return 1;
      } ;;
    status)
      [[ $# -eq 0 ]] || { fail 'status takes no options' 2; return $?; }
      require_local_docker && docker_project_status || {
        fail 'Could not read Compose status.'; return 1;
      } ;;
    logs)
      [[ $# -eq 1 ]] || { fail 'logs requires exactly one allowlisted service' 2; return $?; }
      case "$1" in api|worker|local-docker-worker|scheduler|outbox-relay|provisioning-worker|provisioning-scheduler|migrate|opa|postgres|redis) ;; *) fail "service is not allowlisted: $1" 2; return $? ;; esac
      require_local_docker && docker_service_logs "$1" || {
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
