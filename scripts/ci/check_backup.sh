#!/usr/bin/env bash
# Backup with the project script, restore into a scratch database, compare.
set -euo pipefail
cd "$(dirname "$0")/../.."
dir=$(mktemp -d)
file=$(bash scripts/backup_postgres.sh "$dir")
[ -s "$file" ] && [ "$(stat -c %a "$file")" = "600" ] || { echo "backup ausente ou legível por outros" >&2; exit 1; }
psql_in() { docker compose exec -T postgres sh -c "psql -U \"\$POSTGRES_USER\" -d $1 -v ON_ERROR_STOP=1 -tAc \"$2\""; }
docker compose exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" restore_check'
docker compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d restore_check --exit-on-error' < "$file"
# shellcheck disable=SC2016  # expands inside the container
original=$(psql_in '"$POSTGRES_DB"' "select string_agg(version, ',' order by version) from sus_explorer.schema_migrations")
restored=$(psql_in restore_check "select string_agg(version, ',' order by version) from sus_explorer.schema_migrations")
[ -n "$original" ] && [ "$original" = "$restored" ] || { echo "restauração diverge" >&2; exit 1; }
echo "backup e restauração OK"
