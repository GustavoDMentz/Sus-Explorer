"""Real PostgreSQL and Parquet publication on an isolated test schema."""
from __future__ import annotations

import hashlib
import os
from contextlib import nullcontext
from uuid import uuid4

import duckdb
import pytest
from psycopg import sql

from sus_explorer.data.persistence.database import connect
from sus_explorer.data.persistence.ingest_parquet import ingest_parquet_many
from sus_explorer.data.persistence.migrate import migrate
from sus_explorer.data.parquet_store import published_path
from sus_explorer.duckdb_executor import DuckDBQueryExecutor
from sus_explorer.schemas import QueryPlan
from sus_explorer.disclosure import perturb


pytestmark = pytest.mark.skipif(os.getenv("SUS_EXPLORER_TEST_DB") != "1",
                                reason="Requires disposable PostgreSQL")


@pytest.mark.parametrize("workers", [1, 2])
def test_one_pass_publish_reuse_and_failed_replacement(tmp_path, monkeypatch, workers):
    schema = "parquet_test_" + uuid4().hex
    monkeypatch.setenv("PARQUET_DATA_DIR", str(tmp_path / "parquet"))
    monkeypatch.setenv("ETL_TRANSFORM_WORKERS", str(workers))
    # Cell keys are a keyed hash of each record (SW-20), so the displayed value is
    # computed below from the keys actually stored; perturbation details are covered
    # by tests/unit/test_disclosure_contract.py.
    monkeypatch.setenv("DUCKDB_TEMP_DIRECTORY", str(tmp_path / "duckdb-tmp"))
    (tmp_path / "duckdb-tmp").mkdir()
    source = tmp_path / "official.csv"
    header = "co_documento;co_vacina;dt_vacina;co_municipio_estabelecimento;sg_uf_estabelecimento\n"
    source.write_text(header + "a;9;2026-05-01;1200401;AC\n"
                      + "b;9;2026-05-02;2704302;AL\n"
                      + "c;9;2026-05-02;2704302;\n", encoding="latin-1")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    with connect() as db:
        try:
            migrate(db, schema=schema)
            db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
            db.commit()
            first = ingest_parquet_many(source, year=2026, month=5, ufs=["AC", "AL"],
                                        resource_id="official-test", connection=db,
                                        source_sha256=digest)
            assert {uf: row["records_received"] for uf, row in first.items()} == {"AC": 1, "AL": 1}
            for row in first.values():
                assert row["metadata"]["source_csv_rows"] == 3
                assert row["metadata"]["source_rejection_reasons"] == {"missing_uf": 1}
            for row in first.values():
                path = published_path(row["metadata"])
                assert path is not None
                with duckdb.connect(":memory:") as analytics:
                    assert analytics.execute("SELECT count(*) FROM read_parquet(?)", [str(path)]).fetchone()[0] == 1
            monkeypatch.setattr("sus_explorer.duckdb_executor.connect_reader", lambda: nullcontext(db))
            executor = DuckDBQueryExecutor()
            executor.min_cell_count = 1
            def shown(*ufs):
                files = [str(p) for uf in ufs for p in (tmp_path / "parquet" / f"ano=2026/mes=05/uf={uf}").glob("*.parquet")]
                with duckdb.connect(":memory:") as analytics:
                    count, keys = analytics.execute("SELECT count(*), sum(cell_key) FROM read_parquet(?)",
                                                    [files]).fetchone()
                return perturb(count, keys, 1)

            assert executor.execute(QueryPlan(operation="count", year=2026, month=5, uf="AC")).data["doses"] == shown("AC")
            national = executor.execute(QueryPlan(operation="count", year=2026, month=5))
            assert national.data["doses"] == shown("AC", "AL")
            assert abs(national.data["doses"] - 2) <= 2
            assert len(national.provenance["missing_partitions"]) == 25
            repeated = ingest_parquet_many(source, year=2026, month=5, ufs=["AC", "AL"],
                                           resource_id="official-test", connection=db,
                                           source_sha256=digest)
            assert [repeated[uf]["id"] for uf in ("AC", "AL")] == [first[uf]["id"] for uf in ("AC", "AL")]
            source.write_text(header + "a;9;2026-05-01;1200401;AC\n"
                              + "a;9;2026-05-01;1200401;AC\n", encoding="latin-1")
            with pytest.raises(ValueError, match="duplicado"):
                ingest_parquet_many(source, year=2026, month=5, ufs=["AC"],
                                    resource_id="official-test", connection=db,
                                    source_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
            assert published_path(first["AC"]["metadata"]) is not None
            assert list((tmp_path / "parquet" / "ano=2026/mes=05/uf=AC").glob("*.parquet")) == [
                published_path(first["AC"]["metadata"])]
        finally:
            db.rollback()
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
            db.commit()
