"""SUS-04/05: integrity is fail-closed and provenance says what was really checked."""
import hashlib
import os
import stat
import zipfile

import pytest

from sus_explorer.data import source_verification as sv
from sus_explorer.data.csv_source import hash_file
from sus_explorer.data.parquet_store import published_path
from sus_explorer.data.persistence.ingest_parquet import _transform_chunk
from sus_explorer.data.persistence.integrity_report import report

PARTITION = "ano=2026/mes=05/uf=RS"


@pytest.fixture
def published(tmp_path, monkeypatch):
    monkeypatch.setenv("PARQUET_DATA_DIR", str(tmp_path))
    path = tmp_path / "ano=2026" / "mes=05" / "uf=RS" / "a.parquet"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"0123456789" * 100)
    metadata = {"partition": PARTITION, "parquet_path": str(path),
                "parquet_bytes": path.stat().st_size, "parquet_sha256": hash_file(path)}
    return path, metadata


def test_partition_without_digest_is_refused(published):
    path, metadata = published
    assert published_path(metadata) == path.resolve()
    assert published_path({k: v for k, v in metadata.items() if k != "parquet_sha256"}) is None
    assert published_path(metadata | {"parquet_sha256": "not-a-digest"}) is None


def test_in_place_corruption_with_restored_mtime_is_detected(published):
    path, metadata = published
    assert published_path(metadata)  # fills the digest cache
    stat = path.stat()
    with path.open("r+b") as stream:  # same size, same inode
        stream.seek(10)
        stream.write(b"X")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # ctime still moves
    assert published_path(metadata) is None


def test_substitution_and_removal_are_detected(published):
    path, metadata = published
    replacement = path.with_name("b.parquet")
    replacement.write_bytes(b"9876543210" * 100)
    os.replace(replacement, path)
    assert published_path(metadata) is None
    path.unlink()
    assert published_path(metadata) is None


def test_file_changed_during_query_is_refused(published, monkeypatch):
    from pathlib import Path
    from sus_explorer.data.parquet_store import stat_signature
    from sus_explorer.duckdb_executor import DuckDBQueryExecutor
    from sus_explorer.schemas import QueryPlan
    path, _ = published

    def scan(self, *args):
        path.write_bytes(b"tampered" * 125)
        return {"doses": 50}

    monkeypatch.setattr(DuckDBQueryExecutor, "_scan", scan)
    monkeypatch.setattr("sus_explorer.duckdb_executor.published_partitions", lambda **_: {
        PARTITION: {"year": 2026, "month": 5, "uf": "RS", "path": Path(path),
                    "signature": stat_signature(path)}})
    with pytest.raises(RuntimeError, match="alterada"):
        DuckDBQueryExecutor().execute(QueryPlan(operation="count", year=2026, month=5, uf="RS"))


def test_report_lists_partitions_to_reimport(published):
    path, metadata = published

    class Db:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def execute(self, *_): return self
        def fetchall(self):
            return [{"id": 1, "metadata": metadata},
                    {"id": 2, "metadata": {"partition": "ano=2026/mes=06/uf=RS"}}]

    assert report(lambda: Db()) == [{"partition": "ano=2026/mes=06/uf=RS", "ingestion_run_id": 2,
                                     "state": "sem_hash", "action": "reimportar com ingest-csv --force"}]


def row(day, key="k"):
    return {"co_documento": key, "co_vacina": "9", "dt_vacina": day,
            "co_municipio_estabelecimento": "431490", "sg_uf_estabelecimento": "RS"}


def test_rows_applied_after_the_competence_are_rejected():
    competence = ("2026-05-01", "2026-06-01")
    accepted, counts, _, rejected, in_month = _transform_chunk(
        [(2, row("2026-04-30", "a")), (3, row("2026-05-31", "b")), (4, row("2026-06-01", "c"))],
        frozenset({"RS"}), competence)
    assert len(accepted) == 2 and in_month == 1
    assert counts == {"dt_vacina posterior à competência": 1} and rejected[0]["line"] == 4


def _zip(tmp_path, data, name="vacinacao.csv"):
    path = tmp_path / "official.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, data)
    return path


def _multipart_etag(path, part):
    raw = path.read_bytes()
    digests = [hashlib.md5(raw[i:i + part]).digest() for i in range(0, len(raw), part)]
    return f'"{hashlib.md5(b"".join(digests)).hexdigest()}-{len(digests)}"'


def test_official_zip_is_checked_against_size_etag_and_member(tmp_path, monkeypatch):
    data = os.urandom(300_000)
    csv = tmp_path / "a.csv"
    csv.write_bytes(data)
    archive = _zip(tmp_path, data)
    monkeypatch.setattr(sv, "_MIB", 64 * 1024)  # small parts so the test file has several
    entry = {"content_length": archive.stat().st_size, "resource_id": "r",
             "etag": _multipart_etag(archive, 5 * 64 * 1024)}
    assert sv.verify_official_zip(archive, entry, hash_file(csv))["method"].startswith("catalog_size")
    plain = entry | {"etag": '"' + hashlib.md5(archive.read_bytes()).hexdigest() + '"'}
    assert sv.verify_official_zip(archive, plain, hash_file(csv))
    with pytest.raises(ValueError, match="Tamanho"):
        sv.verify_official_zip(archive, entry | {"content_length": 1}, hash_file(csv))
    with pytest.raises(ValueError, match="ETag"):
        sv.verify_official_zip(archive, entry | {"etag": '"' + "0" * 32 + '-2"'}, hash_file(csv))
    with pytest.raises(ValueError, match="não é o conteúdo"):
        sv.verify_official_zip(archive, plain, "0" * 64)


def test_unchanged_signature_skips_rehashing_but_any_change_forces_it(published, monkeypatch):
    # SW-17: the signature recorded when the digest was computed spares a full re-read
    # after each restart; replacing or writing the file changes it and the hash is checked.
    from sus_explorer.data import parquet_store
    from sus_explorer.data.parquet_store import stat_signature

    path, metadata = published
    metadata = metadata | {"parquet_signature": list(stat_signature(path))}
    reads = []
    monkeypatch.setattr(parquet_store, "_digest", lambda *args: reads.append(args) or metadata["parquet_sha256"])
    assert published_path(metadata) == path.resolve() and reads == []

    monkeypatch.undo()
    monkeypatch.setenv("PARQUET_DATA_DIR", str(path.parents[3]))
    stat = path.stat()
    with path.open("r+b") as stream:  # same size, same inode, mtime restored
        stream.seek(10)
        stream.write(b"X")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert published_path(metadata) is None


def _secret_seen_by_worker(folder):
    os.environ["PARQUET_DATA_DIR"] = folder
    from sus_explorer.data.parquet_store import cell_key_secret

    return cell_key_secret()


def _fresh_folder(monkeypatch, folder):
    from sus_explorer.data import parquet_store

    monkeypatch.setenv("PARQUET_DATA_DIR", str(folder))
    monkeypatch.setattr(parquet_store, "_secrets", {})
    return parquet_store


def test_reimporting_the_same_records_reproduces_the_perturbation_keys(monkeypatch, tmp_path):
    # SW-20: keys were random per import, so the same CSV published different numbers.
    store = _fresh_folder(monkeypatch, tmp_path / "a")
    keys = [store.cell_key(f"doc-{i}") for i in range(200)]
    assert len(set(keys)) > 100  # spread over 0..255
    secret = tmp_path / "a" / store.SECRET_FILE
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600  # created on first use, private
    store = _fresh_folder(monkeypatch, tmp_path / "a")  # a later run reads the same key
    assert [store.cell_key(f"doc-{i}") for i in range(200)] == keys
    store = _fresh_folder(monkeypatch, tmp_path / "b")  # another installation, another key
    assert [store.cell_key(f"doc-{i}") for i in range(200)] != keys


def test_noise_key_is_never_replaced_and_refuses_tampering(monkeypatch, tmp_path):
    store = _fresh_folder(monkeypatch, tmp_path)
    secret = tmp_path / store.SECRET_FILE
    secret.write_text("curto")
    with pytest.raises(RuntimeError, match="Chave de ruído inválida"):
        store.cell_key("doc-1")
    assert secret.read_text() == "curto"  # reported, not silently regenerated
    secret.unlink()
    elsewhere = tmp_path / "fora"
    elsewhere.write_text("a" * 64)
    secret.symlink_to(elsewhere)
    store = _fresh_folder(monkeypatch, tmp_path)
    with pytest.raises(OSError):
        store.cell_key("doc-1")  # never read through a link


def test_concurrent_first_use_agrees_on_one_key(tmp_path):
    import multiprocessing

    context = multiprocessing.get_context("spawn")
    with context.Pool(4) as pool:
        keys = pool.map(_secret_seen_by_worker, [str(tmp_path)] * 8)
    assert len(set(keys)) == 1
    assert [p.name for p in tmp_path.iterdir()] == [".cell_key_secret"]  # no temporary left


def test_identifier_is_stored_once_and_legacy_partitions_stay_valid():
    # SW-19: co_documento was stored twice (also as record_key).
    from sus_explorer.data.parquet_store import LEGACY_COLUMNS, SCHEMA, normalized

    row = normalized({"co_documento": "doc-1", "co_vacina": "9", "dt_vacina": "2026-05-10",
                      "sg_uf_estabelecimento": "RS", "co_municipio_estabelecimento": "4314902"}, "RS")
    assert "co_documento" not in SCHEMA.names and "co_documento" not in row and row["record_key"] == "doc-1"
    assert LEGACY_COLUMNS == set(SCHEMA.names) | {"co_documento"}
