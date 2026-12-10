import json
from pathlib import Path

import duckdb
import pytest

from sus_explorer.data.parquet_store import PartitionWriter, normalized
from sus_explorer.data.persistence.local_csv import import_local_csv
from sus_explorer.document_catalog import profile_for


def sample(tmp_path):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"competences": [{"year": 2026, "month": 11,
        "resource_id": "official-november", "state": "listed_unavailable",
        "url": "https://example.invalid/source.zip"}]}), encoding="utf-8")
    source = tmp_path / "vaccination" / "2026" / "11" / "2026-11.csv"
    source.parent.mkdir(parents=True)
    source.write_text("co_documento;co_vacina;dt_vacina;co_municipio_estabelecimento;sg_uf_estabelecimento\n"
                      "synthetic-1;9;2026-11-01;1200401;AC\n", encoding="latin-1")
    return catalog, source


def test_local_csv_uses_catalog_identity_without_network(tmp_path, monkeypatch):
    catalog, source = sample(tmp_path)
    monkeypatch.setenv("RAW_DATA_DIR", str(tmp_path))
    called = []

    def importer(path, **kwargs):
        called.append((path, kwargs))
        return {"AC": {"id": 1, "status": "SUCCESS", "records_received": 1}}

    result = import_local_csv(catalog=catalog, year=2026, month=11, ufs=["AC"], importer=importer)
    assert result["AC"]["status"] == "SUCCESS"
    assert called == [(source, {"year": 2026, "month": 11, "ufs": ["AC"],
                                "resource_id": "official-november", "force": False,
                                "require_nonempty": True})]


def test_local_csv_rejects_unidentified_or_invalid_source(tmp_path):
    catalog, source = sample(tmp_path)
    source.write_bytes(b"")
    with pytest.raises(ValueError, match="não vazio"):
        import_local_csv(catalog=catalog, year=2026, month=11, ufs=["AC"], csv_path=source)
    with pytest.raises(ValueError, match="ausente"):
        import_local_csv(catalog=catalog, year=2026, month=10, ufs=["AC"], csv_path=source)


def test_small_csv_converts_to_parquet_and_rejects_duplicate(tmp_path, monkeypatch):
    monkeypatch.setenv("PARQUET_DATA_DIR", str(tmp_path / "parquet"))
    monkeypatch.setenv("DUCKDB_MEMORY_LIMIT", "256MB")
    row = {"co_documento": "synthetic-1", "co_vacina": "9", "dt_vacina": "2026-11-01",
           "co_municipio_estabelecimento": "1200401", "sg_uf_estabelecimento": "AC"}
    writer = PartitionWriter(2026, 11, "AC")
    writer.write([normalized(row, "AC")])
    published = writer.publish()
    with duckdb.connect(":memory:") as db:
        assert db.execute("SELECT count(*) FROM read_parquet(?)", [published["parquet_path"]]).fetchone()[0] == 1
    duplicate = PartitionWriter(2026, 11, "AC")
    duplicate.write([normalized(row, "AC"), normalized(row, "AC")])
    try:
        with pytest.raises(ValueError, match="duplicado"):
            duplicate.publish()
    finally:
        duplicate.abort()


def test_relocated_legislation_keeps_provenance():
    path = Path("data/knowledge/legislation/lei-8080-1990.md")
    profile = profile_for(path)
    assert path.is_file()
    assert "planalto.gov.br" in path.read_text(encoding="utf-8")
    assert profile["domain"] == "public_health"
    assert profile["reference_url"] == "https://www.planalto.gov.br/ccivil_03/leis/l8080.htm"
