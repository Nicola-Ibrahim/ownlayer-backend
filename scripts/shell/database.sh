#!/usr/bin/env bash
# Compose-only PostgreSQL shell and Alembic commands.

db_usage() {
  cat <<'EOF'
Usage:
  scripts/db.sh [menu]
  scripts/db.sh psql|status|current|heads|history|branches|check|sql|upgrade [--yes]

All database access runs through the local Docker Compose PostgreSQL or migration
container. The sql action previews upgrade-to-head SQL and never applies it.
EOF
}

db_fail() { printf 'Error: %s\n' "$1" >&2; return 2; }

db_validate_args() {
  ACTION="${1:-}"
  YES=0
  case "$ACTION" in
    psql|status|current|heads|history|branches|check|sql|upgrade) ;;
    *) db_fail 'action must be psql, status, current, heads, history, branches, check, sql, or upgrade'; return 1 ;;
  esac
  shift
  if [[ $# -gt 1 || ( $# -eq 1 && "$1" != "--yes" ) ]]; then
    db_fail 'only --yes is supported for this action'; return 1
  fi
  [[ $# -eq 0 ]] || YES=1
  if [[ "$ACTION" != upgrade && $YES -eq 1 ]]; then
    db_fail '--yes applies only to upgrade'; return 1
  fi
  if [[ "$ACTION" == psql && $# -ne 0 ]]; then
    db_fail 'psql takes no options'; return 1
  fi
  return 0
}

db_compose_alembic() {
  require_local_docker || return $?
  local_compose run --rm --no-deps --pull never migrate alembic "$@"
}

db_compose_migrate() {
  require_local_docker || return $?
  local_compose run --rm --no-deps --pull never migrate
}

db_psql() {
  require_local_docker || return $?
  local exec_args=(exec --user postgres)
  [[ -t 0 ]] || exec_args+=(-T)
  local_compose "${exec_args[@]}" postgres sh -lc \
    'exec psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB"'
}

db_run_action() {
  if [[ "$ACTION" == upgrade && $YES -ne 1 ]]; then
    if [[ $MENU_MODE -ne 1 && ! -t 0 ]]; then
      db_fail 'noninteractive upgrades require --yes'
      return 2
    fi
    if ! menu_confirm 'Upgrade the Compose PostgreSQL database to Alembic head?'; then
      return 0
    fi
    [[ "${MENU_QUIT:-0}" != 1 ]] || return 0
  fi
  if [[ "$ACTION" == psql ]]; then
    db_psql
    return $?
  fi
  printf 'Database: Compose PostgreSQL | Action: %s\n' "$ACTION" >&2
  case "$ACTION" in
    status) db_compose_alembic current && db_compose_alembic heads ;;
    current) db_compose_alembic current ;;
    heads) db_compose_alembic heads ;;
    history) db_compose_alembic history --verbose ;;
    branches) db_compose_alembic branches --verbose ;;
    check) db_compose_alembic check ;;
    sql) db_compose_alembic upgrade head --sql ;;
    upgrade) db_compose_migrate ;;
  esac
}

database_menu() {
  MENU_MODE=1
  YES=0
  while true; do
    menu_choose 'Database management' \
      'PostgreSQL shell|psql inside the Compose database' \
      'Migration status|Compare revision with Alembic head' \
      'Migration history' 'Migration branches' 'Check schema drift' \
      'SQL preview|Preview upgrade SQL without applying it' 'Migration heads' \
      'Upgrade database|Apply migrations to Alembic head'
    case "$MENU_CHOICE" in
      back|quit) return 0 ;;
      1) ACTION=psql ;;
      2) ACTION=status ;;
      3) ACTION=history ;;
      4) ACTION=branches ;;
      5) ACTION=check ;;
      6) ACTION=sql ;;
      7) ACTION=heads ;;
      8) ACTION=upgrade ;;
      *) return 0 ;;
    esac
    YES=0
    menu_run db_run_action
    [[ "${MENU_QUIT:-0}" != 1 ]] || return 0
  done
}

db_main() {
  MENU_MODE=0
  if [[ $# -eq 0 || ( $# -eq 1 && "$1" == menu ) ]]; then
    if [[ -t 0 || ( $# -eq 1 && "$1" == menu ) ]]; then
      database_menu
    else
      db_usage
    fi
  elif [[ $# -eq 1 && ( "$1" == --help || "$1" == -h || "$1" == help ) ]]; then
    db_usage
  else
    db_validate_args "$@" || return $?
    db_run_action
  fi
}
