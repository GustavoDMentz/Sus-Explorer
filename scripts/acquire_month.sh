#!/usr/bin/env bash
# Baixa, confere e importa uma competência inteira (as 27 UFs) com um comando.
#
#   scripts/acquire_month.sh 2026 11            # baixa, importa e apaga o CSV extraído
#   scripts/acquire_month.sh 2026 11 --keep-csv # mantém o CSV
#
# 1. serviço "acquire" (só internet): baixa o ZIP do catálogo, com retomada, e confere
#    tamanho e ETag; extrai o CSV.
# 2. serviço "ingest-csv" (só banco): confere que o CSV é o conteúdo do ZIP e publica.
# 3. apaga o CSV extraído (dezenas de GB); o ZIP oficial fica para reimportações.
#
# Rodar de novo é seguro: um download interrompido é retomado, e um mês já importado
# com o mesmo arquivo não é reprocessado. CATALOG escolhe outro catálogo; DRY_RUN=1
# só mostra os comandos.
set -euo pipefail

usage() { echo "uso: $0 ANO MES [--keep-csv]" >&2; exit 2; }
[[ $# -ge 2 && $# -le 3 ]] || usage
year=$1 month=$2 keep_csv=${3:-}
[[ $year =~ ^20[0-9]{2}$ && $month =~ ^([1-9]|0[1-9]|1[0-2])$ ]] || usage
[[ -z $keep_csv || $keep_csv == --keep-csv ]] || usage
mm=$(printf '%02d' "$((10#$month))")

catalog=${CATALOG:-$(ls data/manifests/opendatasus-pni-*.json 2>/dev/null | sort | tail -n 1)}
[[ -n $catalog ]] || { echo "Catálogo não encontrado em data/manifests/" >&2; exit 1; }
inside="/data/raw/vaccination/$year/$mm/$year-$mm"
host_csv="${RAW_DATA_DIR:-./data/raw}/vaccination/$year/$mm/$year-$mm.csv"

run() {
  echo "+ $*"
  [[ ${DRY_RUN:-0} == 1 ]] || "$@"
}

run docker compose --profile ingest run --rm acquire \
  --catalog "$catalog" --year "$year" --month "$mm"
run docker compose --profile ingest run --rm ingest-csv \
  --catalog "$catalog" --year "$year" --month "$mm" --ufs todas \
  --file "$inside.csv" --source-zip "$inside.zip"
if [[ -z $keep_csv ]]; then
  run rm -f -- "$host_csv"
fi
echo "Competência $mm/$year importada. Confira a aba Disponibilidade dos dados."
