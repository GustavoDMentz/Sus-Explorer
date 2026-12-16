"""Application dates and publication competences select different records."""

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sus_explorer.data.parquet_store import stat_signature, SCHEMA, normalized
from sus_explorer.duckdb_executor import DuckDBQueryExecutor
from sus_explorer.schemas import QueryPlan


def test_application_date_reads_later_published_records(tmp_path, monkeypatch):
    publications = {}
    for month, dates in ((9, ["2026-09-05"] * 6),
                         (11, ["2026-09-06"] * 6 + ["2026-11-02"] * 6)):
        folder = tmp_path / f"ano=2026/mes={month:02d}/uf=RS"
        folder.mkdir(parents=True)
        path = folder / "data.parquet"
        rows = [normalized({"co_documento": f"{month}-{index}", "co_vacina": "9",
                            "dt_vacina": date, "sg_uf_estabelecimento": "RS",
                            "co_municipio_estabelecimento": "4314902"}, "RS") | {"cell_key": 14}  # zero noise
                for index, date in enumerate(dates)]
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path)
        publications[f"ano=2026/mes={month:02d}/uf=RS"] = {
            "year": 2026, "month": month, "uf": "RS", "path": path,
            "signature": stat_signature(path)}

    monkeypatch.setattr("sus_explorer.duckdb_executor.published_partitions",
                        lambda **kwargs: {key: value for key, value in publications.items()
                                          if kwargs.get("labels") is None or key in kwargs["labels"]})
    executor = DuckDBQueryExecutor(min_cell_count=5)
    common = {"operation": "count", "year": 2026, "month": 9, "uf": "RS"}
    published = executor.execute(QueryPlan(**common))
    applied = executor.execute(QueryPlan(**common, date_basis="application"))
    assert published.data["doses"] == 6
    assert applied.data["doses"] == 12
    assert applied.provenance["date_basis"] == "application"
    with pytest.raises(FileNotFoundError, match="confirmar zero"):
        executor.execute(QueryPlan(operation="count", year=2026, month=10,
                                   uf="RS", date_basis="application"))
