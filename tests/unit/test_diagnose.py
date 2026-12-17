import pytest

from sus_explorer.diagnose import StorageBudget


def test_storage_budget_separates_operational_categories():
    budget = StorageBudget(temporary_gib=8, postgres_gib=100, indexes_gib=20,
                           wal_gib=25, margin_gib=30)
    assert budget.total_gib == 183
    assert budget.complete is True
    budget.validate()


def test_storage_budget_rejects_negative_estimates():
    with pytest.raises(ValueError, match="negativas"):
        StorageBudget(wal_gib=-1).validate()


def test_storage_budget_marks_unknown_categories_incomplete():
    budget = StorageBudget(temporary_gib=7.1)
    assert budget.total_gib == 7.1
    assert budget.complete is False


def test_default_run_checks_current_storage_and_shows_sanitized_causes(tmp_path, monkeypatch, capsys):
    # SW-32: without the five budget flags the old check was always PENDING, and errors showed
    # only the exception class. Now the Parquet folder and free space are checked by default.
    import sus_explorer.diagnose as diagnose
    from sus_explorer.data.persistence import database

    (tmp_path / "parquet").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PARQUET_DATA_DIR", str(tmp_path / "parquet"))
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")

    def refused():
        raise ConnectionError("connection to postgres://leitor:segredo123@db:5432 refused")

    monkeypatch.setattr(database, "connect_reader", refused)
    diagnose.run()
    out = capsys.readouterr().out
    assert "OK Pasta Parquet" in out and "OK Armazenamento" in out
    assert "ConnectionError: connection to postgres://leitor:" in out and "segredo123" not in out
    assert "consulta por filtros funciona sem ele" in out


def test_every_service_failure_tells_the_user_what_to_do():
    from sus_explorer.streamlit_ui import SERVICE_GUIDANCE, service_guidance, status_message
    for code in SERVICE_GUIDANCE:
        payload = {"failure": {"code": code}}
        assert status_message(payload)[0] == "service"
        assert service_guidance(payload).endswith(f"Código: `{code}`.")
    assert "Consultar por filtros" in service_guidance({"failure": {"code": "MODEL_UNAVAILABLE"}})
