#!/usr/bin/env bash
# Dumps the Compose database (runs, audit and legal texts) to a private file.
#   scripts/backup_postgres.sh /caminho/fora/do/volume
# Restore:
#   docker compose exec -T postgres sh -c \
#     'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < arquivo.dump
set -euo pipefail
umask 077

destination="${1:?uso: backup_postgres.sh DIRETORIO_DESTINO}"
mkdir -p "$destination"
destination="$(cd "$destination" && pwd)"
cd "$(dirname "$0")/.."

file="$destination/sus_explorer-$(date +%Y%m%dT%H%M%S).dump"
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$file.partial"
mv "$file.partial" "$file"
echo "$file"
