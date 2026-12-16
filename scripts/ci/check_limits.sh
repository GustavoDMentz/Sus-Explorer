#!/usr/bin/env bash
# SUS-14 in real containers: the limits the kernel enforces, containment of a
# runaway process, access modes and the published address. Runs after
# check_isolation.sh (postgres, ollama and model-gateway already up).
set -euo pipefail
cd "$(dirname "$0")/../.."
fail() { echo "FALHA: $*" >&2; exit 1; }
run() { docker compose run --rm --no-deps -T "$@"; }
# Start time, restarts and OOM kills: unchanged means the service was not affected.
state() { for svc in postgres ollama model-gateway; do
  docker inspect -f "$svc {{.State.Status}} {{.State.StartedAt}} {{.RestartCount}} oom={{.State.OOMKilled}}" "$(docker compose ps -q "$svc")"
done; }

# 1. Long-running services carry memory, CPU and process limits.
for svc in postgres ollama model-gateway; do
  id=$(docker compose ps -q "$svc")
  [ -n "$id" ] || fail "$svc não está rodando"
  read -r mem cpu pids < <(docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}} {{.HostConfig.PidsLimit}}' "$id")
  for value in "$mem" "$cpu" "$pids"; do
    [[ "$value" =~ ^[1-9][0-9]*$ ]] || fail "$svc sem limite (memória=$mem nanocpus=$cpu processos=$pids)"
  done
  echo "$svc: memória=$mem nanocpus=$cpu processos=$pids"
done

# 2. What the kernel applies to the application (cgroup v2), with the defaults.
limits=$(run app sh -c 'cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/pids.max /sys/fs/cgroup/cpu.max' | tr '\n' ' ')
[ "$limits" = "3221225472 256 200000 100000 " ] || fail "cgroup da app inesperado: $limits"
echo "app (cgroup): $limits"

# 3. A fork loop is stopped by the process limit.
out=$(run app python - <<'PY'
import subprocess
procs = []
try:
    while len(procs) < 1000:
        procs.append(subprocess.Popen(["sleep", "30"]))
    print("SEM_LIMITE", len(procs))
except OSError:
    print("CONTIDO", len(procs))
finally:
    for proc in procs:
        proc.kill()
PY
)
if ! [[ "$out" =~ ^CONTIDO\ ([0-9]+)$ ]] || [ "${BASH_REMATCH[1]}" -ge 256 ]; then
  fail "processos não contidos: $out"
fi
echo "processos: $out"

# 4. Memory beyond the limit kills only that container (limit lowered to keep CI fast).
before=$(state)
set +e
out=$(APP_MEMORY_LIMIT=256m run app python -c "b = b'x' * (1536 << 20); print('SEM_LIMITE')" 2>&1)
rc=$?
set -e
if [[ "$out" == *SEM_LIMITE* ]] || { [ "$rc" != "137" ] && [[ "$out" != *MemoryError* ]]; }; then
  fail "memória não contida (código $rc)"
fi
echo "memória: contida (código $rc)"
after=$(state)
[ "$before" = "$after" ] || fail "estouro de memória afetou outros serviços: $before -> $after"
# shellcheck disable=SC2016  # expands inside the container
answer=$(docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select 1"')
[ "$answer" = "1" ] || fail "banco não responde após o estouro"
echo "outros serviços intactos: $(echo "$after" | tr '\n' ';')"

# 5. Access configuration refused in the real image.
if run -e SUS_ACCESS_MODE=local -e SUS_BIND_ADDRESS=0.0.0.0 app \
     python -c "from sus_explorer.auth import access_mode; access_mode()" 2>/dev/null; then
  fail "modo local aceitou 0.0.0.0"
fi
if run -e SUS_ACCESS_MODE=network app \
     python -c "import os; from sus_explorer.auth import load_users; load_users(os.environ['SUS_AUTH_USERS_FILE'])" 2>/dev/null; then
  fail "modo de rede aceitou arquivo de usuários vazio"
fi

# 6. Network mode: nothing without login, wrong password refused, lockout, usage limits.
run -e SUS_ACCESS_MODE=network -e SUS_AUTH_USERS_FILE=/tmp/users app python - <<'PY'
import os
from unittest.mock import Mock, patch
from streamlit.testing.v1 import AppTest
from sus_explorer import auth, rate_limit

PASSWORD = "senha-sintetica-de-ci"
with open("/tmp/users", "w", encoding="utf-8") as handle:
    handle.write(f"ana:viewer:{auth.hash_password(PASSWORD)}\n")

service = Mock()
with patch("sus_explorer.service.SUSExplorer", lambda: service):
    def fresh():
        at = AppTest.from_file("/app/app.py", default_timeout=60)
        at.session_state["local_explorer"] = service
        return at.run()

    def login(at, password):
        at.text_input(key="login_user").set_value("ana")
        at.text_input(key="login_password").set_value(password)
        return at.button[0].click().run()

    at = fresh()
    assert not at.exception, at.exception
    assert [field.label for field in at.text_input] == ["Usuário", "Senha"]
    assert not at.chat_input and not at.dataframe, "conteúdo exibido sem login"
    for _ in range(auth.MAX_FAILURES):
        at = login(fresh(), "errada")
        assert "auth" not in at.session_state
    at = login(fresh(), PASSWORD)
    assert "auth" not in at.session_state, "login aceito durante o bloqueio"
    service.ask.assert_not_called()

limit = int(os.environ["SUS_MAX_QUERIES_PER_USER_PER_MINUTE"])
allowed = [rate_limit.allow_query("ana", now=1000.0 + i / 10) for i in range(limit + 1)]
assert allowed == [True] * limit + [False], allowed
print("login e limites de uso OK")
PY

# 7. The published port answers on loopback only.
docker compose up -d --no-deps app
for _ in $(seq 1 30); do
  curl -fsS http://127.0.0.1:8501/_stcore/health >/dev/null 2>&1 && break
  sleep 2
done
curl -fsS http://127.0.0.1:8501/_stcore/health >/dev/null || fail "app não respondeu em 127.0.0.1"
[ "$(docker compose port app 8501)" = "127.0.0.1:8501" ] || fail "porta publicada fora do loopback"
external=$(hostname -I | awk '{print $1}')
if curl -fsS -m 5 "http://$external:8501/_stcore/health" >/dev/null 2>&1; then
  fail "app acessível por $external"
fi
docker compose stop app
echo "limites e acesso OK"
