from datetime import datetime, timezone
from unittest.mock import MagicMock

from sus_explorer.availability import (inspect_availability, official_status, api_capability,
                                       official_catalogue, _catalogue_cache)


def database(records):
    db = MagicMock()
    db.__enter__.return_value = db
    db.__exit__.return_value = False
    db.execute.return_value.fetchall.return_value = records
    return db


def test_separates_local_absence_from_located_official_resource():
    manifest = {"errors": {}, "competences": [{
        "year": 2026, "month": 5, "state": "available", "http_status": 200,
        "content_length": 123, "url": "https://official.example/2026-05.zip",
    }]}
    result = inspect_availability(uf="RS", year=2026, connect_db=lambda: database([]),
                                  catalogue=lambda _years: manifest)
    may = result["rows"][4]
    assert may["Disponibilidade local"] == "Dados não adquiridos"
    assert may["Fonte oficial"] == "Recurso oficial localizado"
    assert may["Registros locais"] is None


def test_marks_running_and_reconciled_local_states_without_remote_call():
    records = [
        {"status": "RUNNING", "records_received": 4, "updated_at": datetime.now(timezone.utc),
         "finished_at": None, "metadata": {"partition": "ano=2026/mes=05/uf=RS"}},
        {"status": "SUCCESS", "records_received": 9, "updated_at": None,
         "finished_at": datetime.now(timezone.utc),
         "metadata": {"partition": "ano=2026/mes=06/uf=RS", "source_rows": 9}},
    ]
    result = inspect_availability(uf="RS", year=2026, connect_db=lambda: database(records))
    assert result["remote_checked"] is False
    assert result["rows"][4]["Disponibilidade local"] == "Aquisição em andamento"
    assert result["rows"][5]["Disponibilidade local"] == "Dados disponíveis e reconciliados"


def test_remote_failure_and_api_capability_are_not_collapsed():
    assert official_status(None, catalogue_ok=False)[0] == "Fonte temporariamente indisponível"
    assert api_capability(2021) == "Consulta parcialmente suportada"
    assert api_capability(2026) == "Consulta não suportada para esta UF"


def test_manual_refresh_bypasses_the_fifteen_minute_catalogue_cache():
    _catalogue_cache.clear()
    calls = []

    def discover(years, *, check_files):
        calls.append((years, check_files))
        return {"errors": {}, "competences": [], "checked_at": "2026-12-03T12:00:00+00:00"}

    try:
        official_catalogue(2026, discover_catalogue=discover)
        official_catalogue(2026, discover_catalogue=discover)
        official_catalogue(2026, force_refresh=True, discover_catalogue=discover)
        assert calls == [([2026], True), ([2026], True)]
    finally:
        _catalogue_cache.clear()
