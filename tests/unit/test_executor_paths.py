"""Executor paths that had no test: time series, latency, vaccine filter and grouping (SW-27).

Every scenario is synthetic and small; counts above the threshold may move by the
±2 perturbation, so they are compared with that tolerance.
"""

import threading

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import sus_explorer.duckdb_executor as executor_module
from sus_explorer.data.parquet_store import SCHEMA, normalized, stat_signature
from sus_explorer.duckdb_executor import DuckDBQueryExecutor
from sus_explorer.schemas import QueryPlan

TOLERANCE = 2
BCG = "15"  # code of BCG in the versioned terminology snapshot


def record(month, index, **fields):
    base = {"co_documento": f"{month}-{index}", "co_vacina": "9", "ds_vacina": "OUTRA",
            "dt_vacina": f"2026-{month:02d}-10", "sg_uf_estabelecimento": "RS",
            "co_municipio_estabelecimento": "4314902"}
    return normalized(base | fields, "RS")


@pytest.fixture
def publish(tmp_path, monkeypatch):
    publications = {}

    def add(month, rows):
        label = f"ano=2026/mes={month:02d}/uf=RS"
        folder = tmp_path / label
        folder.mkdir(parents=True)
        path = folder / "data.parquet"
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path)
        publications[label] = {"year": 2026, "month": month, "uf": "RS", "path": path,
                               "signature": stat_signature(path)}

    monkeypatch.setattr(
        "sus_explorer.duckdb_executor.published_partitions",
        lambda **kwargs: {key: value for key, value in publications.items()
                          if kwargs.get("labels") is None or key in kwargs["labels"]})
    return add


def series(**extra):
    return QueryPlan(operation="timeseries", uf="RS", start_year=2026, start_month=8,
                     end_year=2026, end_month=10, **extra)


def test_timeseries_by_publication_reports_each_month_and_the_gap(publish):
    publish(8, [record(8, i) for i in range(20)])
    publish(10, [record(10, i) for i in range(40)])  # September was never published
    result = DuckDBQueryExecutor(min_cell_count=5).execute(series())
    by_period = {row["period"]: row["doses"] for row in result.data["rows"]}
    assert set(by_period) == {"2026-08", "2026-10"}
    assert abs(by_period["2026-08"] - 20) <= TOLERANCE
    assert abs(by_period["2026-10"] - 40) <= TOLERANCE
    assert result.provenance["missing_partitions"] == ["ano=2026/mes=09/uf=RS"]
    assert any("não estavam disponíveis" in warning for warning in result.warnings)


def test_timeseries_by_application_moves_late_records_to_their_month(publish):
    # Published in October, applied in August: the application basis counts them in August.
    publish(8, [record(8, i) for i in range(10)])
    publish(10, [record(10, i, dt_vacina="2026-08-20") for i in range(30)]
            + [record(10, 100 + i) for i in range(10)])
    rows = DuckDBQueryExecutor(min_cell_count=5).execute(series(date_basis="application")).data["rows"]
    by_period = {row["period"]: row["doses"] for row in rows}
    assert abs(by_period["2026-08"] - 40) <= TOLERANCE
    assert by_period["2026-09"] is None  # no publication and nothing applied: unknown, not zero
    assert abs(by_period["2026-10"] - 10) <= TOLERANCE


def test_latency_measures_days_and_ignores_negative_delays(publish):
    rows = [record(9, i, dt_entrada_rnds="2026-09-12") for i in range(20)]       # 2 days
    rows += [record(9, 100 + i, dt_entrada_rnds="2026-09-20") for i in range(20)]  # 10 days
    rows += [record(9, 200 + i, dt_entrada_rnds="2026-09-01") for i in range(5)]   # before the dose
    publish(9, rows)
    data = DuckDBQueryExecutor(min_cell_count=5).execute(
        QueryPlan(operation="latency", uf="RS", year=2026, month=9)).data
    assert data["median_days"] == 6.0
    assert data["p90_days"] == 10.0
    assert abs(data["n_valid"] - 40) <= TOLERANCE


def test_vaccine_text_matches_terminology_codes_and_names(publish):
    publish(9, [record(9, i, co_vacina=BCG, ds_vacina="") for i in range(15)]      # by code
               + [record(9, 50 + i, co_vacina="999", ds_vacina="BCG ID") for i in range(10)]  # by name
               + [record(9, 100 + i) for i in range(30)])                           # other vaccines
    data = DuckDBQueryExecutor(min_cell_count=5).execute(
        QueryPlan(operation="count", uf="RS", year=2026, month=9, vaccine_text="bcg")).data
    assert abs(data["doses"] - 25) <= TOLERANCE


def test_vaccine_filter_fails_closed_without_terminology(publish, monkeypatch):
    publish(9, [record(9, i) for i in range(10)])

    def broken(text):
        raise OSError("snapshot adulterado")

    monkeypatch.setattr(executor_module.terminology, "resolve_text", broken)
    with pytest.raises(RuntimeError, match="Terminologia de vacinas indisponível"):
        DuckDBQueryExecutor(min_cell_count=5).execute(
            QueryPlan(operation="count", uf="RS", year=2026, month=9, vaccine_text="bcg"))


def test_group_by_vaccine_uses_official_names_and_survives_missing_terminology(publish, monkeypatch):
    publish(9, [record(9, i, co_vacina=BCG) for i in range(30)] + [record(9, 100 + i) for i in range(10)])
    plan = QueryPlan(operation="group", group_by="vaccine", uf="RS", year=2026, month=9)
    rows = DuckDBQueryExecutor(min_cell_count=5).execute(plan).data["rows"]
    assert rows[0]["code"] == BCG and rows[0]["official_display"] == "BCG"

    def broken(code):
        raise OSError("snapshot adulterado")

    monkeypatch.setattr(executor_module.terminology, "lookup", broken)
    result = DuckDBQueryExecutor(min_cell_count=5).execute(plan)
    assert result.data["rows"][0]["official_display"] is None
    assert executor_module.TERMINOLOGY_WARNING in result.warnings


def test_concurrent_scans_are_bounded(publish, monkeypatch):
    publish(9, [record(9, i) for i in range(10)])
    full = threading.BoundedSemaphore(1)
    full.acquire()
    monkeypatch.setattr(executor_module, "_query_slots", lambda: full)
    monkeypatch.setenv("DUCKDB_QUEUE_TIMEOUT", "0.05")
    with pytest.raises(TimeoutError, match="simultâneas"):
        DuckDBQueryExecutor(min_cell_count=5).execute(
            QueryPlan(operation="count", uf="RS", year=2026, month=9))


@pytest.mark.parametrize("value", ["0", "17"])
def test_concurrency_setting_is_bounded(monkeypatch, value):
    executor_module._query_slots.cache_clear()
    monkeypatch.setenv("DUCKDB_MAX_CONCURRENT", value)
    try:
        with pytest.raises(ValueError, match="DUCKDB_MAX_CONCURRENT"):
            executor_module._query_slots()
    finally:
        executor_module._query_slots.cache_clear()
