from datetime import datetime, timezone
from unittest.mock import MagicMock
import pyarrow as pa
import pyarrow.parquet as pq

from sus_explorer.availability import (inspect_availability, official_status,
                                       official_catalogue, _catalogue_cache)
from sus_explorer.data.parquet_store import SCHEMA


def database(records):
    db = MagicMock()
    db.__enter__.return_value = db
    db.__exit__.return_value = False
    db.execute.return_value.fetchall.return_value = records
    return db


from sus_explorer.data.csv_source import hash_file


def published_record(tmp_path, partition, rows):
    path = tmp_path.joinpath(*partition.split("/"), "published.parquet")
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pydict({name: [None] * rows for name in SCHEMA.names},
                                        schema=SCHEMA), path)
    return {"status": "SUCCESS", "records_received": rows, "records_inserted": rows,
            "finished_at": datetime.now(timezone.utc),
            "metadata": {"partition": partition, "storage": "parquet",
                         "source_rows": rows, "parquet_rows": rows,
                         "parquet_path": str(path), "parquet_bytes": path.stat().st_size,
                         "parquet_sha256": hash_file(path)}}


def test_separates_local_absence_from_located_official_resource():
    manifest = {"errors": {}, "competences": [{
        "year": 2026, "month": 5, "state": "available", "http_status": 200,
        "content_length": 123, "url": "https://official.example/2026-05.zip",
    }]}
    result = inspect_availability(uf="RS", year=2026, connect_db=lambda: database([]),
                                  catalogue=lambda _years: manifest)
    may = result["rows"][4]
    assert may["Disponibilidade local"] == "Dados não processados"
    assert may["Fonte oficial"] == "Recurso oficial localizado"
    assert may["Registros locais"] is None


def test_marks_running_and_reconciled_local_states_without_remote_call(tmp_path, monkeypatch):
    monkeypatch.setenv("PARQUET_DATA_DIR", str(tmp_path))
    records = [
        {"status": "RUNNING", "records_received": 4, "updated_at": datetime.now(timezone.utc),
         "finished_at": None, "metadata": {"partition": "ano=2026/mes=05/uf=RS", "storage": "parquet"}},
        published_record(tmp_path, "ano=2026/mes=06/uf=RS", 9),
    ]
    result = inspect_availability(uf="RS", year=2026, connect_db=lambda: database(records))
    assert result["remote_checked"] is False
    assert result["rows"][4]["Disponibilidade local"] == "Ingestão em andamento"
    assert result["rows"][5]["Disponibilidade local"] == "Dados disponíveis e reconciliados"


def test_remote_failure_is_not_local_zero():
    assert official_status(None, catalogue_ok=False)[0] == "Fonte temporariamente indisponível"


def test_failed_retry_does_not_hide_published_partition(tmp_path, monkeypatch):
    monkeypatch.setenv("PARQUET_DATA_DIR", str(tmp_path))
    partition = "ano=2026/mes=05/uf=RS"
    records = [
        {"id": 2, "status": "FAILED", "records_received": 0,
         "metadata": {"partition": partition, "storage": "parquet"}},
        {"id": 1, **published_record(tmp_path, partition, 9)},
    ]
    result = inspect_availability(uf="RS", year=2026, connect_db=lambda: database(records))
    assert result["rows"][4]["Disponibilidade local"] == "Dados disponíveis e reconciliados"
    assert result["rows"][4]["Registros locais"] == 9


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


def test_revision_of_the_official_file_after_import_is_flagged():
    from sus_explorer.availability import (REVISION_CHANGED, REVISION_NEWER, REVISION_UNCHANGED,
                                           REVISION_UNKNOWN, source_revision)
    imported = datetime(2026, 12, 1, tzinfo=timezone.utc)
    entry = {"etag": '"abc-3"', "content_length": 100, "last_modified": "Fri, 05 Dec 2026 10:00:00 GMT"}
    verified = {"source_etag": '"abc-3"', "source_content_length": 100, "finished_at": imported}
    assert source_revision(verified, entry) == REVISION_UNCHANGED
    assert source_revision(verified, entry | {"etag": '"def-3"'}) == REVISION_CHANGED
    assert source_revision(verified, entry | {"content_length": 101}) == REVISION_CHANGED
    declared = {"source_etag": None, "finished_at": imported}
    assert source_revision(declared, entry) == REVISION_NEWER
    assert source_revision(declared, entry | {"last_modified": "Fri, 07 Aug 2026 15:20:38 GMT"}) == REVISION_UNKNOWN
    assert source_revision(None, entry) is None and source_revision(verified, None) is None
