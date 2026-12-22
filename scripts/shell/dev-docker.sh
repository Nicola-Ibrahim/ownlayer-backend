#!/usr/bin/env bash
# Local Compose operations and interactive service routing.

require_infrastructure_profile_when_enabled() {
  local enabled server_enabled terraform_enabled
  enabled="$(doppler run --config dev --no-fallback --preserve-env=false -- bash -c \
    'printf "%s\\n%s\\n" "${BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED:-false}" "${BACKEND_TERRAFORM_EXECUTION_ENABLED:-false}"')" \
    || { fail 'Could not read infrastructure capability settings from Doppler.'; return 1; }
  IFS=$' \t\n' read -r server_enabled terraform_enabled <<< "${enabled//$'\n'/ }"
  case "$server_enabled" in
    true|True|TRUE|1|yes|Yes|YES|on|On|ON|t|T|y|Y) ;;
    *) server_enabled=false ;;
  esac
  case "$terraform_enabled" in
    true|True|TRUE|1|yes|Yes|YES|on|On|ON|t|T|y|Y) ;;
    *) terraform_enabled=false ;;
  esac
  if [[ "$server_enabled" == true || "$terraform_enabled" == true ]]; then
    fail 'Doppler enables customer infrastructure execution. Start with `scripts/dev.sh up --infrastructure`.'
    return 1
  fi
}

require_local_docker_profile() {
  local enabled selected="$1"
  enabled="$(doppler run --project "${DEVOPS_HUB_DOPPLER_PROJECT:-developers-hub}" \
    --config dev --no-fallback --preserve-env=false -- bash -c \
    'printf "%s\\n" "${BACKEND_LOCAL_PROVIDER_ENABLED:-false}"')" \
    || { fail 'Could not read the local Docker provider setting from Doppler.'; return 1; }
  case "$enabled" in
    true|True|TRUE|1|yes|Yes|YES|on|On|ON|t|T|y|Y)
      if [[ "$selected" != true ]]; then
        fail 'Doppler enables local Docker provisioning. Start with `scripts/dev.sh up --local-docker`.'
        return 1
      fi
      ;;
    *)
      if [[ "$selected" == true ]]; then
        fail '`--local-docker` requires BACKEND_LOCAL_PROVIDER_ENABLED=true in Doppler.'
        return 1
      fi
      ;;
  esac
}

require_role_service_tokens() {
  local with_infrastructure="$1" missing
  local -a required_tokens=(
    DOPPLER_API_SERVICE_TOKEN
    DOPPLER_DATABASE_SERVICE_TOKEN
    DOPPLER_APPLICATION_WORKER_SERVICE_TOKEN
    DOPPLER_RELAY_SERVICE_TOKEN
    DOPPLER_SCHEDULER_SERVICE_TOKEN
  )
  if [[ "$with_infrastructure" == true ]]; then
    required_tokens+=(
      DOPPLER_PROVISIONING_WORKER_SERVICE_TOKEN
      DOPPLER_PROVISIONING_SCHEDULER_SERVICE_TOKEN
    )
  fi
  missing="$(doppler run --project "${DEVOPS_HUB_DOPPLER_PROJECT:-developers-hub}" \
    --config dev --no-fallback --preserve-env=false -- bash -c '
      for token_name in "$@"; do
        if [ -z "$(printenv "$token_name" || true)" ]; then
          printf "%s\n" "$token_name"
        fi
      done
    ' -- "${required_tokens[@]}")" || {
    fail 'Could not verify the role-scoped Doppler Service Tokens.'
    return 1
  }
  if [[ -n "$missing" ]]; then
    fail "Doppler dev config is missing role-scoped Service Tokens: ${missing//$'\n'/, }."
    return 1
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
  require_doppler_ready || return 1
  require_role_service_tokens "$with_infrastructure" || return 1
  if [[ "$with_infrastructure" != true ]]; then
    require_infrastructure_profile_when_enabled || return 1
  fi
  require_local_docker_profile "$with_local_docker" || return 1
  require_local_docker || return 1
  local build_option=--build
  [[ "$build_images" == true ]] || build_option=--no-build
  if [[ "$with_infrastructure" == true && "$with_local_docker" == true ]]; then
    local_compose --profile infrastructure --profile local-docker up "$build_option" --scale worker=0
  elif [[ "$with_infrastructure" == true ]]; then
    local_compose --profile infrastructure up "$build_option"
  elif [[ "$with_local_docker" == true ]]; then
    local_compose --profile local-docker up "$build_option" --scale worker=0
  else
    local_compose up "$build_option"
  fi
}

docker_cli() {
  local action="$1"; shift
  case "$action" in
    up) docker_start "$@" ;;
    down)
      [[ $# -eq 0 ]] || { fail 'down takes no options' 2; return $?; }
      require_doppler_ready && require_local_docker && local_compose --profile infrastructure --profile local-docker down --remove-orphans || { fail 'Compose shutdown failed.'; return 1; } ;;
    status)
      [[ $# -eq 0 ]] || { fail 'status takes no options' 2; return $?; }
      require_doppler_ready && require_local_docker && local_compose --profile infrastructure --profile local-docker ps || { fail 'Could not read Compose status.'; return 1; } ;;
    logs)
      [[ $# -eq 1 ]] || { fail 'logs requires exactly one allowlisted service' 2; return $?; }
      case "$1" in api|worker|local-docker-worker|scheduler|outbox-relay|provisioning-worker|provisioning-scheduler|migrate|opa|postgres|redis) ;; *) fail "service is not allowlisted: $1" 2; return $? ;; esac
      require_doppler_ready && require_local_docker && local_compose --profile infrastructure --profile local-docker logs --follow "$1" || { fail 'Could not read service logs.'; return 1; } ;;
  esac
}

docker_menu() {
  local choice selected index
  local -a services
  services=(
    api
    worker
    local-docker-worker
    scheduler
    outbox-relay
    provisioning-worker
    provisioning-scheduler
    migrate
    opa
    postgres
    redis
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
