"""Current DuckDB queries preserve vaccine and sex filters over local Parquet."""
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sus_explorer.data.csv_source import hash_file
from sus_explorer.data.parquet_store import SCHEMA, normalized
from sus_explorer.duckdb_executor import DuckDBQueryExecutor
from sus_explorer.schemas import QueryPlan


class Reader:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, *_):
        return self

    def fetchall(self):
        return self.rows


def test_vaccine_and_sex_filters_use_published_local_partition(tmp_path, monkeypatch):
    monkeypatch.setenv("PARQUET_DATA_DIR", str(tmp_path))
    partition = tmp_path / "ano=2026" / "mes=11" / "uf=RS"
    partition.mkdir(parents=True)
    path = partition / "data.parquet"
    records = []
    for index in range(12):
        row = {"co_documento": f"synthetic-{index}", "co_vacina": "9" if index < 6 else "33",
               "dt_vacina": "2026-11-01", "co_municipio_estabelecimento": "4314902",
               "sg_uf_estabelecimento": "RS", "tp_sexo_paciente": "F" if index < 6 else "M"}
        # Neutral cell keys (14 each: sums 84 and 168 give zero noise), so the filter
        # semantics are checked on exact counts; perturbation is tested elsewhere.
        records.append(normalized(row, "RS") | {"cell_key": 14})
    pq.write_table(pa.Table.from_pylist(records, schema=SCHEMA), path)
    metadata = {"partition": "ano=2026/mes=11/uf=RS", "storage": "parquet",
                "source_rows": 12, "parquet_rows": 12, "parquet_path": str(path),
                "parquet_bytes": path.stat().st_size, "parquet_sha256": hash_file(path)}
    monkeypatch.setattr("sus_explorer.duckdb_executor.connect_reader",
                        lambda: Reader([{"metadata": metadata, "status": "SUCCESS", "finished_at": None,
                                 "records_received": 12, "records_inserted": 12}]))
    executor = DuckDBQueryExecutor()
    base = {"year": 2026, "month": 11, "uf": "RS"}
    assert executor.execute(QueryPlan(operation="count", **base)).data["doses"] == 12
    assert executor.execute(QueryPlan(operation="count", vaccine_code="9", sex="F", **base)).data["doses"] == 6
    assert executor.execute(QueryPlan(operation="count", vaccine_code="9", sex="M", **base)).data["doses"] == 0


def test_missing_local_partition_is_unavailable(monkeypatch):
    monkeypatch.setattr("sus_explorer.duckdb_executor.connect_reader", lambda: Reader([]))
    with pytest.raises(FileNotFoundError):
        DuckDBQueryExecutor().execute(QueryPlan(operation="count", year=2026, month=11, uf="RS"))
