#!/usr/bin/env bash
set -euo pipefail
export DOCKER_HOST="${DOCKER_HOST:-unix:///run/user/$(id -u)/docker.sock}"

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
environment="$(basename -- "$(dirname -- "$(dirname -- "$script_dir")")")"
case "$environment" in
    development|production) ;;
    *) echo "Cannot determine deployment environment from script path." >&2; exit 2 ;;
esac
compose_overlay="compose.$environment.yaml"
cd "$script_dir/../.."
backup_directory="${1:-./deployment/backups}"
mkdir -p -- "$backup_directory"
chmod 700 "$backup_directory"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_file="$(mktemp "$backup_directory/postgres-$timestamp.XXXXXX.dump")"
checksum_file="${backup_file}.sha256"
remove_incomplete_backup() {
    rm -f "$backup_file" "$checksum_file"
}
trap remove_incomplete_backup ERR
trap 'remove_incomplete_backup; exit 130' INT
trap 'remove_incomplete_backup; exit 143' TERM

docker compose -f compose.yaml -f "$compose_overlay" exec -T database \
    sh -ec 'pg_dump --username="$POSTGRES_USER" --format=custom --no-owner --no-acl \
        --dbname="$POSTGRES_DB"' \
    > "$backup_file"
test -s "$backup_file"
docker compose -f compose.yaml -f "$compose_overlay" exec -T database \
    pg_restore --list < "$backup_file" > /dev/null
(
    cd -- "$(dirname -- "$backup_file")"
    sha256sum -- "$(basename -- "$backup_file")" > "$(basename -- "$checksum_file")"
)
chmod 600 "$backup_file" "$checksum_file"
trap - ERR INT TERM
printf 'Created PostgreSQL backup: %s\nChecksum: %s\n' \
    "$backup_file" "$checksum_file"
