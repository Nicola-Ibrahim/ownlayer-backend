#!/usr/bin/env bash
# Local Compose operations and interactive service routing.

docker_start() {
  local with_infrastructure=false
  if [[ $# -eq 1 && "$1" == '--infrastructure' ]]; then
    with_infrastructure=true
  elif [[ $# -ne 0 ]]; then
    fail 'up accepts only --infrastructure' 2
    return $?
  fi
  require_doppler_ready || return 1
  require_local_docker || return 1
  if [[ "$with_infrastructure" == true ]]; then
    local_compose --profile infrastructure up --build
  else
    local_compose up --build
  fi
}

docker_cli() {
  local action="$1"; shift
  case "$action" in
    up) docker_start "$@" ;;
    down)
      [[ $# -eq 0 ]] || { fail 'down takes no options' 2; return $?; }
      require_doppler_ready && require_local_docker && local_compose --profile infrastructure down --remove-orphans || { fail 'Compose shutdown failed.'; return 1; } ;;
    status)
      [[ $# -eq 0 ]] || { fail 'status takes no options' 2; return $?; }
      require_doppler_ready && require_local_docker && local_compose --profile infrastructure ps || { fail 'Could not read Compose status.'; return 1; } ;;
    logs)
      [[ $# -eq 1 ]] || { fail 'logs requires exactly one allowlisted service' 2; return $?; }
      case "$1" in api|worker|scheduler|outbox-relay|infrastructure-worker|infrastructure-scheduler|migrate|opa|postgres|redis) ;; *) fail "service is not allowlisted: $1" 2; return $? ;; esac
      require_doppler_ready && require_local_docker && local_compose --profile infrastructure logs --follow "$1" || { fail 'Could not read service logs.'; return 1; } ;;
  esac
}

docker_menu() {
  local choice selected index
  local -a services
  services=(api worker scheduler outbox-relay infrastructure-worker infrastructure-scheduler migrate opa postgres redis)
  while true; do
    menu_choose 'Local Docker' 'Start full platform' 'Stop services' 'Service status' 'Follow service logs'
    choice="$MENU_CHOICE"
    case "$choice" in
      quit|back) return 0 ;;
      1)
        menu_run docker_start ;;
      2) menu_run docker_cli down ;;
      3) menu_run docker_cli status ;;
      4)
        menu_choose 'Choose a service' api worker scheduler outbox-relay infrastructure-worker infrastructure-scheduler migrate opa postgres redis
        selected="$MENU_CHOICE"
        case "$selected" in
          quit) return 0 ;;
          back) continue ;;
          *) index=$((selected - 1)); menu_run docker_cli logs "${services[$index]}" ;;
        esac ;;
    esac
  done
}
