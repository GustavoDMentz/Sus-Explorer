#!/usr/bin/env bash
# Dumps the Compose database (runs, audit and legal texts) to a private file, and
# copies the privacy-noise key of the Parquet folder next to it.
#   scripts/backup_postgres.sh /caminho/fora/do/volume
# Restore:
#   docker compose exec -T postgres sh -c \
#     'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < arquivo.dump
#   cp arquivo.dump.cell_key_secret data/parquet/.cell_key_secret   (antes de reimportar)
set -euo pipefail
umask 077

destination="${1:?uso: backup_postgres.sh DIRETORIO_DESTINO}"
mkdir -p "$destination"
destination="$(cd "$destination" && pwd)"
cd "$(dirname "$0")/.."

file="$destination/sus_explorer-$(date +%Y%m%dT%H%M%S).dump"
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$file.partial"
mv "$file.partial" "$file"

# The noise key is created by the first import; with it, reimporting the official
# ZIPs reproduces the published numbers exactly.
parquet_dir=$(grep -E '^PARQUET_DATA_DIR=' .env 2>/dev/null | tail -n 1 | cut -d= -f2- || true)
key="${parquet_dir:-./data/parquet}/.cell_key_secret"
if [ -f "$key" ] && [ ! -L "$key" ]; then
  cp "$key" "$file.cell_key_secret"
fi
echo "$file"
