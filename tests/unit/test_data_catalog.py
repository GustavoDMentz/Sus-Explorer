from datetime import datetime, timezone
from unittest.mock import MagicMock
import pytest
from sus_explorer.data_catalog import inspect_competencies


def fake_db(records):
    db = MagicMock()
    db.__enter__ = MagicMock(return_value=db)
    db.__exit__ = MagicMock(return_value=False)
    db.execute.return_value.fetchall.return_value = records
    return db


def test_catalog_reports_completed_partition_and_absence():
    db = fake_db([{"id": 7, "status": "SUCCESS", "records_received": 9,
                   "metadata": {"partition": "ano=2026/mes=05/uf=RS", "source_rows": 9},
                   "finished_at": datetime(2026, 5, 12, tzinfo=timezone.utc)}])
    result = inspect_competencies(uf="RS", year=2026, connect_db=lambda: db)
    assert len(result["rows"]) == 12
    assert result["rows"][4]["Período"] == "05/2026"
    assert result["rows"][4]["Disponibilidade local"] == "Dados disponíveis e reconciliados"
    assert result["rows"][4]["Registros locais"] == 9
    assert result["rows"][0]["Disponibilidade local"] == "Dados não adquiridos"
    assert result["rows"][0]["Registros locais"] is None


def test_incomplete_partition_is_not_available():
    db = fake_db([{"id": 8, "status": "PARTIAL", "records_received": 8,
                   "metadata": {"partition": "ano=2026/mes=05/uf=RS", "source_rows": 9},
                   "finished_at": datetime(2026, 5, 12, tzinfo=timezone.utc)}])
    result = inspect_competencies(uf="RS", year=2026, connect_db=lambda: db)
    assert result["rows"][4]["Disponibilidade local"] == "Dados adquiridos e processados parcialmente"
    assert result["rows"][4]["Registros locais"] == 8


@pytest.mark.parametrize("uf,year", [("R", 2026), ("rs", 2026), ("RS", 1999), ("RS", 2101)])
def test_catalog_rejects_invalid_parameters(uf, year):
    with pytest.raises(ValueError):
        inspect_competencies(uf=uf, year=year, connect_db=lambda: fake_db([]))
