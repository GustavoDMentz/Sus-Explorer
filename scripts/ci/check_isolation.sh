#!/usr/bin/env bash
# Real-container checks of the Compose topology (CI job "containers").
set -euo pipefail
cd "$(dirname "$0")/../.."
app() { docker compose run --rm --no-deps -T app "$@"; }
fail() { echo "FALHA: $*" >&2; exit 1; }

[ "$(app id -u)" != "0" ] || fail "app roda como root"
if app sh -c 'touch /app/probe' 2>/dev/null; then fail "sistema de arquivos da app é gravável"; fi
if app python -c "import socket; socket.create_connection(('ollama', 11434), timeout=5)" 2>/dev/null; then
  fail "app alcança o Ollama diretamente"
fi
app python -c "import socket; socket.create_connection(('postgres', 5432), timeout=5)" || fail "app não alcança o banco"

docker compose up -d --no-deps model-gateway
for _ in $(seq 1 20); do
  code=$(app python - <<'PY' || true
import urllib.request, urllib.error
try:
    urllib.request.urlopen(urllib.request.Request("http://model-gateway:11435/api/pull", data=b"{}", method="POST"), timeout=5)
    print(200)
except urllib.error.HTTPError as exc:
    print(exc.code)
except OSError:
    print(0)
PY
)
  [ "$code" != "0" ] && break
  sleep 2
done
[ "$code" = "403" ] || fail "gateway não recusou /api/pull (HTTP $code)"

if docker compose exec -T ollama bash -c 'exec 3<>/dev/tcp/postgres/5432' 2>/dev/null; then
  fail "Ollama alcança o banco"
fi
if docker compose exec -T postgres sh -c 'getent hosts registry.ollama.ai' >/dev/null 2>&1; then
  fail "banco tem saída para a internet"
fi
echo "isolamento OK"
