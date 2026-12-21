#!/usr/bin/env bash
set -euo pipefail
export DOCKER_HOST="${DOCKER_HOST:-unix:///run/user/$(id -u)/docker.sock}"

if [[ $# -ne 1 || ! -f "$1" || ! -s "$1" ]]; then
    echo "Usage: $0 <non-empty PostgreSQL custom-format backup>" >&2
    exit 2
fi
backup_file="$(cd -- "$(dirname -- "$1")" && pwd)/$(basename -- "$1")"
if [[ -f "${backup_file}.sha256" ]]; then
    (
        cd -- "$(dirname -- "$backup_file")"
        sha256sum --check "$(basename -- "${backup_file}.sha256")"
    )
fi
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
environment="$(basename -- "$(dirname -- "$(dirname -- "$script_dir")")")"
case "$environment" in
    development) environment_label="DEVELOPMENT" ;;
    production) environment_label="PRODUCTION" ;;
    *) echo "Cannot determine deployment environment from script path." >&2; exit 2 ;;
esac
compose_overlay="compose.$environment.yaml"
cd "$script_dir/../.."
docker compose -f compose.yaml -f "$compose_overlay" exec -T database \
    pg_restore --list < "$backup_file" > /dev/null
printf 'This replaces data in the %s PostgreSQL database.\n' "$environment_label"
confirmation_phrase="RESTORE $environment_label DATABASE"
printf 'Type %s to continue: ' "$confirmation_phrase"
IFS= read -r confirmation
if [[ "$confirmation" != "$confirmation_phrase" ]]; then
    echo "Restore cancelled." >&2
    exit 1
fi

docker compose -f compose.yaml -f "$compose_overlay" stop application https
docker compose -f compose.yaml -f "$compose_overlay" exec -T database \
    sh -ec 'pg_restore --username="$POSTGRES_USER" --clean --if-exists \
        --no-owner --no-acl --single-transaction \
        --dbname="$POSTGRES_DB"' < "$backup_file"
docker compose -f compose.yaml -f "$compose_overlay" up -d application https
printf 'Restore completed. Verify application and database health before reopening traffic.\n'
