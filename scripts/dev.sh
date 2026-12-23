#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SHELL_DIR="${SCRIPT_DIR}/shell"
source "${SHELL_DIR}/menu.sh"
source "${SHELL_DIR}/docker.sh"

usage() {
  cat <<'USAGE'
Usage:
  scripts/dev.sh [menu]
  scripts/dev.sh help
  scripts/dev.sh up [--infrastructure] [--local-docker] [--no-build]
  scripts/dev.sh down | status | logs SERVICE
  scripts/dev.sh db [ACTION]
  scripts/db.sh [menu]
  scripts/dev.sh clean [--apply]

With no arguments, the interactive menu starts when stdin is a TTY; otherwise
help is shown. Application services, PostgreSQL access and migrations run through Doppler,
the local Docker Engine/Desktop and the repository's single development Compose file. AWS
deployment does not use this Compose stack.
USAGE
}

fail() { printf 'Error: %s\n' "$1" >&2; return "${2:-1}"; }

source "${SHELL_DIR}/cleanup.sh"
source "${SHELL_DIR}/database.sh"

dev_menu() {
  local choice
  while true; do
    menu_choose 'Developer workspace' \
      'Docker management|Containers, status and logs' \
      'Database management|psql shell and migrations'
    choice="$MENU_CHOICE"
    case "$choice" in
      quit|back) return 0 ;;
      1) docker_menu ;;
      2) database_menu ;;
    esac
    [[ "${MENU_QUIT:-0}" != 1 ]] || return 0
  done
}

if [[ $# -eq 0 ]]; then
  if [[ -t 0 ]]; then set -- menu; else usage; exit 0; fi
fi
command_name="$1"
shift
cd "$REPO_ROOT"

case "$command_name" in
  __configured-up)
    configured_docker_start "$@"
    ;;
  help|--help|-h) usage ;;
  menu)
    [[ $# -eq 0 ]] || { fail 'menu takes no options' 2; exit $?; }
    dev_menu
    ;;
  up|down|status|logs) docker_cli "$command_name" "$@" ;;
  db) db_main "$@" ;;
  clean) cleanup_cli "$@" ;;
  *) usage >&2; fail "unknown command: $command_name" 2; exit $? ;;
esac
