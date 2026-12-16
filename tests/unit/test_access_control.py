"""SUS-14: who may use the interface, and how much."""
import time
from pathlib import Path
from unittest.mock import Mock

import duckdb
import pytest
from streamlit.testing.v1 import AppTest

from sus_explorer import auth, rate_limit
from sus_explorer.duckdb_executor import _connect

APP = str(Path(__file__).resolve().parents[2] / "app.py")
PASSWORD = "senha-de-teste-longa"


@pytest.fixture
def users_file(tmp_path, monkeypatch):
    path = tmp_path / "users"
    path.write_text(f"ana:admin:{auth.hash_password(PASSWORD)}\nbia:viewer:{auth.hash_password(PASSWORD)}\n")
    monkeypatch.setenv("SUS_ACCESS_MODE", "network")
    monkeypatch.setenv("SUS_AUTH_USERS_FILE", str(path))
    monkeypatch.setattr(auth, "THROTTLE", auth.Throttle())
    return path


def app(monkeypatch):
    service = Mock()
    monkeypatch.setattr("sus_explorer.service.SUSExplorer", lambda: service)
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["local_explorer"] = service
    return at, service


def login(at, name, password):
    at.text_input(key="login_user").set_value(name)
    at.text_input(key="login_password").set_value(password)
    at.button[0].click().run()


def test_network_mode_shows_nothing_without_login(users_file, monkeypatch):
    at, service = app(monkeypatch)
    at.run()
    assert not at.exception
    assert [field.label for field in at.text_input] == ["Usuário", "Senha"]
    assert not at.chat_input and not at.dataframe
    login(at, "ana", "errada")
    assert any("inválidos" in item.value for item in at.error)
    assert "auth" not in at.session_state
    service.ask.assert_not_called()


def test_valid_login_opens_the_app_and_viewer_cannot_refresh_sources(users_file, monkeypatch):
    at, _ = app(monkeypatch)
    at.run()
    login(at, "bia", PASSWORD)
    assert not at.exception and at.session_state["auth"]["role"] == "viewer"
    at.session_state["active_section"] = "Disponibilidade"
    at.run()
    assert not [b for b in at.button if b.key == "catalog_refresh_remote"]


def test_repeated_failures_lock_the_user(users_file):
    users = auth.load_users(users_file)
    throttle, now = auth.Throttle(), 1000.0
    for _ in range(auth.MAX_FAILURES):
        assert auth.authenticate("ana", "errada", users, throttle=throttle, now=now) is None
    with pytest.raises(auth.LockedOut):
        auth.authenticate("ana", PASSWORD, users, throttle=throttle, now=now + 1)
    assert auth.authenticate("ana", PASSWORD, users, throttle=throttle, now=now + auth.LOCK_SECONDS + 1) == "admin"


def test_sessions_expire():
    now = time.monotonic()
    assert auth.session_valid({"started": now, "last_seen": now}, now + 60)
    assert not auth.session_valid({"started": now, "last_seen": now}, now + auth.IDLE_SECONDS + 1)
    assert not auth.session_valid({"started": now, "last_seen": now + auth.ABSOLUTE_SECONDS}, now + auth.ABSOLUTE_SECONDS + 1)


@pytest.mark.parametrize("env,message", [
    ({"SUS_ACCESS_MODE": "local", "SUS_BIND_ADDRESS": "0.0.0.0"}, "loopback"),
    ({"SUS_ACCESS_MODE": "network", "SUS_AUTH_USERS_FILE": "/nonexistent"}, "usuários"),
    ({"SUS_ACCESS_MODE": "public"}, "local ou network"),
])
def test_unsafe_configurations_refuse_to_serve(monkeypatch, env, message):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("SUS_AUTH_USERS_FILE", raising=False) if "SUS_AUTH_USERS_FILE" not in env else None
    at, service = app(monkeypatch)
    at.run()
    assert any(message in item.value for item in at.error)
    assert not at.chat_input
    service.ask.assert_not_called()


def test_empty_users_template_is_refused(tmp_path):
    template = Path(__file__).resolve().parents[2] / "config" / "users.empty"
    with pytest.raises(auth.AccessError, match="vazio"):
        auth.load_users(template)


def test_short_passwords_are_refused():
    with pytest.raises(ValueError):
        auth.hash_password("curta")


def test_per_user_and_global_limits(monkeypatch):
    monkeypatch.setattr(rate_limit, "_windows", {})
    monkeypatch.setenv("SUS_MAX_QUERIES_PER_USER_PER_MINUTE", "2")
    monkeypatch.setenv("SUS_MAX_QUERIES_PER_MINUTE", "3")
    t = 5000.0
    assert [rate_limit.allow_query("ana", now=t + i) for i in range(3)] == [True, True, False]
    assert rate_limit.allow_query("bia", now=t + 3)
    assert not rate_limit.allow_query("caio", now=t + 4)  # global budget spent
    assert rate_limit.allow_query("caio", now=t + 61)


def test_long_scan_is_interrupted(tmp_path, monkeypatch):
    from sus_explorer.duckdb_executor import DuckDBQueryExecutor
    monkeypatch.setenv("DUCKDB_QUERY_TIMEOUT_SECONDS", "0.3")
    executor = DuckDBQueryExecutor()

    def slow(self, connection, *args):
        return connection.execute("SELECT count(*) FROM range(1000000000000)").fetchone()

    monkeypatch.setattr(DuckDBQueryExecutor, "_run", slow)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        executor._scan(None, [], [], [], [], [], False, [])
    assert time.monotonic() - started < 10


def test_temporary_disk_is_capped(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKDB_TEMP_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("DUCKDB_MAX_TEMP_SIZE", "64MB")
    connection = _connect([])
    try:
        size = connection.execute("SELECT value FROM duckdb_settings() WHERE name='max_temp_directory_size'").fetchone()[0]
        assert size.replace(" ", "") in {"64.0MiB", "61.0MiB", "64MB", "61.0MB", "64.0MB"}, size
    finally:
        connection.close()
