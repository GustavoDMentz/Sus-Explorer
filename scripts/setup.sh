#!/usr/bin/env bash
# Prepara uma instalação nova: .env com senhas aleatórias e as pastas de dados.
#
#   scripts/setup.sh
#
# Nunca sobrescreve um .env existente. Depois dele:
#   docker compose up -d --build
#   scripts/acquire_month.sh ANO MES
set -euo pipefail
cd "$(dirname "$0")/.."

random() { openssl rand -hex "$1" 2>/dev/null || python3 -c "import secrets; print(secrets.token_hex($1))"; }

if [[ -e .env ]]; then
  echo ".env já existe; nada foi alterado nele."
else
  umask 077
  while IFS= read -r line; do
    case "$line" in
      POSTGRES_PASSWORD=|POSTGRES_*_PASSWORD=) echo "${line}$(random 16)" ;;
      SUS_CELL_KEY_SECRET=) echo "${line}$(random 32)" ;;
      *) echo "$line" ;;
    esac
  done < .env.example > .env
  printf 'APP_UID=%s\nAPP_GID=%s\n' "$(id -u)" "$(id -g)" >> .env
  echo ".env criado com senhas e segredo aleatórios (permissão 600). Guarde uma cópia junto dos backups."
fi

mkdir -p data/raw data/parquet data/staging/duckdb-tmp
echo "Pastas de dados prontas em ./data."
echo "Próximos passos: docker compose up -d --build; depois scripts/acquire_month.sh ANO MES."
