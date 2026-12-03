"""Streaming import of an explicitly identified OpenDataSUS SI-PNI CSV file."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .database import allow_long_ingestion_statement, connect_ingest
from ..zip_guard import check_archive
from .immunization_transform import project
from .payload_policy import PAYLOAD_ALLOWLIST_VERSION
from .operational_events import event
from .repositories import IngestionRunRepository, OperationalPersistence


REQUIRED = {"co_documento", "co_vacina", "dt_vacina",
            "co_municipio_estabelecimento", "sg_uf_estabelecimento"}
UFS = set("AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO".split())


@contextmanager
def _open_reader(path: Path, *, encoding: str, delimiter: str,
                 zip_member: str | None = None):
    if zip_member is not None or zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            members = [item.filename for item in archive.infolist()
                       if not item.is_dir() and item.filename.lower().endswith(".csv")]
            if zip_member is None:
                if len(members) != 1:
                    raise ValueError("ZIP deve conter exatamente um CSV ou informar --member")
                zip_member = members[0]
            if zip_member not in members:
                raise ValueError("Membro CSV não encontrado no ZIP")
            check_archive(archive, zip_member)
            with archive.open(zip_member) as binary, io.TextIOWrapper(
                    binary, encoding=encoding, newline="") as stream:
                yield csv.DictReader(stream, delimiter=delimiter)
        return
    if zip_member is not None:
        raise ValueError("--member só pode ser usado com arquivo ZIP")
    with path.open("r", encoding=encoding, newline="") as stream:
        yield csv.DictReader(stream, delimiter=delimiter)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _snapshot(path: Path, *, encoding: str, delimiter: str,
              zip_member: str | None = None, uf: str | None = None):
    digest = _hash_file(path)
    with _open_reader(path, encoding=encoding, delimiter=delimiter,
                      zip_member=zip_member) as reader:
        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)) or REQUIRED - set(reader.fieldnames):
            raise ValueError("CSV sem colunas obrigatórias ou com cabeçalhos duplicados")
        if uf is not None and "sg_uf_estabelecimento" not in reader.fieldnames:
            raise ValueError("CSV sem a UF de estabelecimento para filtrar a partição")
        count = sum(1 for row in reader if uf is None or row.get("sg_uf_estabelecimento") == uf)
    if _hash_file(path) != digest:
        raise ValueError("Arquivo CSV/ZIP mudou durante a leitura de validação")
    return {"sha256": digest, "rows": count}


def snapshot_by_uf(path: Path, *, encoding: str, delimiter: str, ufs: list[str],
                   zip_member: str | None = None) -> dict:
    """Validate one archive and count several UFs in a single decompression pass."""
    selected = set(ufs)
    digest = _hash_file(path)
    counts = {uf: 0 for uf in selected}
    with _open_reader(path, encoding=encoding, delimiter=delimiter, zip_member=zip_member) as reader:
        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)) or REQUIRED - set(reader.fieldnames):
            raise ValueError("CSV sem colunas obrigatórias ou com cabeçalhos duplicados")
        for row in reader:
            uf = row.get("sg_uf_estabelecimento")
            if uf in counts:
                counts[uf] += 1
    if _hash_file(path) != digest:
        raise ValueError("Arquivo CSV/ZIP mudou durante a leitura de validação")
    return {"sha256": digest, "rows": counts}


def _counts(db, run_id, source, resource_id):
    allow_long_ingestion_statement(db)
    return db.execute("""SELECT
       (SELECT count(*) FROM datasus_raw_record_observations WHERE ingestion_run_id=%s) AS observed,
       (SELECT count(*) FROM datasus_raw_record_observations o JOIN datasus_raw_records r ON r.id=o.raw_record_id
         WHERE o.ingestion_run_id=%s AND r.first_ingestion_run_id=%s) AS inserted,
       (SELECT count(*) FROM datasus_raw_record_observations o JOIN datasus_raw_records r ON r.id=o.raw_record_id
         WHERE o.ingestion_run_id=%s AND r.last_change_run_id=%s AND r.first_ingestion_run_id<>%s) AS updated,
       (SELECT count(*) FROM datasus_raw_records WHERE source=%s AND resource_type='immunization' AND source_resource_id=%s) AS raw_count,
       (SELECT count(*) FROM datasus_raw_record_observations o
         JOIN datasus_raw_records r ON r.id=o.raw_record_id
         JOIN immunization_records i ON i.source_record_id=r.id
         WHERE o.ingestion_run_id=%s AND o.revision=r.revision AND i.source_revision=r.revision) AS projected
       """, (run_id, run_id, run_id, run_id, run_id, run_id, source, resource_id, run_id)).fetchone()


def ingest_csv(path: Path, *, year: int, month: int, uf: str, resource_id: str,
               encoding: str = "utf-8-sig", delimiter: str = ",", batch_size: int = 1000,
               connection=None, zip_member: str | None = None, progress=None) -> dict:
    if type(year) is not int or not 2020 <= year <= 2100 or type(month) is not int or not 1 <= month <= 12 or uf not in UFS:
        raise ValueError("Partição inválida")
    if not resource_id or len(resource_id) > 300 or any(char.isspace() for char in resource_id):
        raise ValueError("Identificador oficial do recurso inválido")
    if encoding not in ("utf-8-sig", "latin-1") or delimiter not in (",", ";") or not 1 <= batch_size <= 10000:
        raise ValueError("Formato ou lote inválido")
    path = path.resolve(strict=True)
    source = "opendatasus-csv"
    resource = f"{resource_id}/ano={year}/mes={month:02d}/uf={uf}"
    partition = f"ano={year}/mes={month:02d}/uf={uf}"
    snapshot = _snapshot(path, encoding=encoding, delimiter=delimiter,
                         zip_member=zip_member, uf=uf)
    metadata = {"partition": partition, "source_sha256": snapshot["sha256"],
                "source_rows": snapshot["rows"], "identity_column": "co_documento",
                "schema_version": 2, "source_filename": path.name,
                "payload_allowlist_version": PAYLOAD_ALLOWLIST_VERSION,
                "snapshot_id": f"{resource}@{snapshot['sha256'][:16]}"}
    own_connection = connection is None
    db = connection or connect_ingest()
    run_id = None
    locked = False
    try:
        locked = db.execute("SELECT pg_try_advisory_lock(91627135, hashtext(%s)) AS acquired", (resource,)).fetchone()["acquired"]
        if not locked:
            raise RuntimeError("Outra ingestão ocupa esta partição")
        runs = IngestionRunRepository(db)
        # We hold the partition lock, so no live importer owns a RUNNING run: it is an
        # orphan (the process died). Close it before looking at the latest state.
        for orphan in db.execute("""SELECT id FROM datasus_ingestion_runs
                WHERE source=%s AND resource_type='immunization' AND source_resource_id=%s
                  AND status='RUNNING' ORDER BY id""", (source, resource)).fetchall():
            counts = _counts(db, orphan["id"], source, resource)
            runs.finish(orphan["id"], status="FAILED", records_received=counts["observed"],
                        records_inserted=counts["inserted"], records_updated=counts["updated"],
                        error_summary="Orphaned run closed: no live importer held the partition lock")
            db.commit()
            event("csv_ingestion_orphan_closed", level="WARNING", ingestion_run_id=orphan["id"])
        latest = db.execute("""SELECT * FROM datasus_ingestion_runs
            WHERE source=%s AND resource_type='immunization' AND source_resource_id=%s
            ORDER BY id DESC LIMIT 1""", (source, resource)).fetchone()
        if latest and latest["status"] == "SUCCESS" and latest["metadata"] == metadata:
            purged = db.execute("""SELECT 1 FROM datasus_purge_audit
                WHERE NOT dry_run AND scope='partition' AND partition=%s AND purged_at > %s""",
                (partition, latest["finished_at"])).fetchone()
            if not purged:           # a purged partition must be importable again
                return latest
        run = runs.start(source=source, resource_type="immunization", source_resource_id=resource, metadata=metadata)
        run_id = run["id"]
        db.commit()
        persisted = OperationalPersistence(db)
        seen = 0
        fetched_at = datetime.now(timezone.utc)
        # The whole snapshot is ONE transaction: readers keep seeing the previous snapshot
        # until the commit swaps everything at once, and any failure rolls back to it.
        with db.transaction():
            with _open_reader(path, encoding=encoding, delimiter=delimiter,
                              zip_member=zip_member) as reader:
                while True:
                    batch = []
                    while len(batch) < batch_size:
                        row = next(reader, None)
                        if row is None:
                            break
                        if row.get("sg_uf_estabelecimento") == uf:
                            batch.append(row)
                    if not batch:
                        break
                    for row in batch:
                        seen += 1
                        key, payload, projection = project(row, uf)
                        if projection.application_date.year != year or projection.application_date.month != month:
                            raise ValueError("Data de vacinação fora da competência selecionada")
                        persisted.save_immunization(
                            source=source, resource_type="immunization", source_resource_id=resource,
                            record_key=key, external_id=key, payload=payload, fetched_at=fetched_at,
                            ingestion_run_id=run_id, projection=projection)
                    event("csv_ingestion_batch", ingestion_run_id=run_id, rows_seen=seen)
                    if progress:
                        progress(seen)
            if _hash_file(path) != snapshot["sha256"] or seen != snapshot["rows"]:
                raise ValueError("Arquivo CSV mudou durante a ingestão")
            counts = _counts(db, run_id, source, resource)
            event("csv_ingestion_reconciled", ingestion_run_id=run_id, rows_seen=seen,
                  observed=counts["observed"], projected=counts["projected"],
                  raw_count=counts["raw_count"], retired=max(counts["raw_count"] - counts["observed"], 0))
            if counts["observed"] < seen:
                raise ValueError(f"co_documento duplicado no arquivo: {seen - counts['observed']} linha(s) repetida(s)")
            # Records of the previous snapshot absent from this one stay stored but are not
            # observed by this run, so the executor no longer serves them (raw_count >= observed).
            if not (counts["observed"] == counts["projected"] == seen) or counts["raw_count"] < counts["observed"]:
                raise ValueError("Contagens da importação não conferem")
            result = runs.finish(run_id, status="SUCCESS", records_received=seen,
                                 records_inserted=counts["inserted"], records_updated=counts["updated"])
        event("csv_ingestion_completed", ingestion_run_id=run_id, rows_seen=seen)
        return result
    except Exception as exc:
        db.rollback()
        if run_id is not None:
            try:
                counts = _counts(db, run_id, source, resource)
                runs.finish(run_id, status="FAILED", records_received=counts["observed"],
                            records_inserted=counts["inserted"], records_updated=counts["updated"],
                            error_summary="CSV ingestion failed: " + type(exc).__name__)
                db.commit()
            except Exception:
                db.rollback()
        event("csv_ingestion_failed", level="ERROR", ingestion_run_id=run_id, error_type=type(exc).__name__)
        raise
    finally:
        if locked:
            try:
                db.execute("SELECT pg_advisory_unlock(91627135, hashtext(%s))", (resource,))
                db.commit()
            except Exception:
                db.rollback()
        if own_connection:
            db.close()


def ingest_csv_many(path: Path, *, year: int, month: int, ufs: list[str], resource_id: str,
                    encoding: str = "latin-1", delimiter: str = ";", batch_size: int = 1000,
                    connection=None, progress=None) -> dict[str, dict]:
    """Ingest selected UFs with two archive passes, rather than two per UF.

    The first pass validates the schema and counts each selected UF.  The
    second pass routes rows into bounded per-UF batches and persists all open
    partitions in one transaction, so readers never see a partly refreshed
    competence.  It intentionally retains the same raw identities, revisions,
    source hash and reconciliation checks as :func:`ingest_csv`.
    """
    selected = sorted(set(ufs))
    if len(selected) < 2 or any(uf not in UFS for uf in selected):
        raise ValueError("Lista de UFs inválida para ingestão conjunta")
    if not 1 <= batch_size <= 10000:
        raise ValueError("Lote inválido")
    path = path.resolve(strict=True)
    snapshot = snapshot_by_uf(path, encoding=encoding, delimiter=delimiter, ufs=selected)
    source = "opendatasus-csv"
    own_connection = connection is None
    db = connection or connect_ingest()
    locks: list[str] = []
    runs = IngestionRunRepository(db)
    pending: dict[str, tuple[str, dict, dict]] = {}
    try:
        for uf in selected:
            resource = f"{resource_id}/ano={year}/mes={month:02d}/uf={uf}"
            acquired = db.execute("SELECT pg_try_advisory_lock(91627135, hashtext(%s)) AS acquired", (resource,)).fetchone()["acquired"]
            if not acquired:
                raise RuntimeError("Outra ingestão ocupa uma partição da competência")
            locks.append(resource)
            partition = f"ano={year}/mes={month:02d}/uf={uf}"
            metadata = {"partition": partition, "source_sha256": snapshot["sha256"],
                        "source_rows": snapshot["rows"][uf], "identity_column": "co_documento",
                        "schema_version": 2, "source_filename": path.name,
                        "payload_allowlist_version": PAYLOAD_ALLOWLIST_VERSION,
                        "snapshot_id": f"{resource}@{snapshot['sha256'][:16]}"}
            latest = db.execute("""SELECT * FROM datasus_ingestion_runs
                WHERE source=%s AND resource_type='immunization' AND source_resource_id=%s
                ORDER BY id DESC LIMIT 1""", (source, resource)).fetchone()
            if latest and latest["status"] == "SUCCESS" and latest["metadata"] == metadata:
                pending[uf] = (resource, metadata, latest)
            else:
                pending[uf] = (resource, metadata, runs.start(source=source, resource_type="immunization",
                                                               source_resource_id=resource, metadata=metadata))
        db.commit()
        active = {uf: item for uf, item in pending.items() if item[2]["status"] == "RUNNING"}
        if active:
            persisted = OperationalPersistence(db)
            seen = {uf: 0 for uf in active}
            fetched_at = datetime.now(timezone.utc)
            buffers = {uf: [] for uf in active}

            def flush(uf: str):
                for row in buffers[uf]:
                    key, payload, projection = project(row, uf)
                    if projection.application_date.year != year or projection.application_date.month != month:
                        raise ValueError("Data de vacinação fora da competência selecionada")
                    persisted.save_immunization(source=source, resource_type="immunization",
                        source_resource_id=active[uf][0], record_key=key, external_id=key,
                        payload=payload, fetched_at=fetched_at, ingestion_run_id=active[uf][2]["id"], projection=projection)
                    seen[uf] += 1
                buffers[uf].clear()
                if progress:
                    progress(sum(seen.values()))

            with db.transaction():
                with _open_reader(path, encoding=encoding, delimiter=delimiter) as reader:
                    for row in reader:
                        uf = row.get("sg_uf_estabelecimento")
                        if uf in active:
                            buffers[uf].append(row)
                            if len(buffers[uf]) >= batch_size:
                                flush(uf)
                for uf in active:
                    flush(uf)
                if _hash_file(path) != snapshot["sha256"]:
                    raise ValueError("Arquivo CSV mudou durante a ingestão")
                for uf, (resource, _metadata, run) in active.items():
                    counts = _counts(db, run["id"], source, resource)
                    expected = snapshot["rows"][uf]
                    if seen[uf] != expected or counts["observed"] != counts["projected"] or counts["observed"] != expected or counts["raw_count"] < counts["observed"]:
                        raise ValueError("Contagens da importação não conferem")
                    runs.finish(run["id"], status="SUCCESS", records_received=expected,
                                records_inserted=counts["inserted"], records_updated=counts["updated"])
        return {uf: item[2] for uf, item in pending.items()}
    except Exception as exc:
        db.rollback()
        for _uf, (resource, _metadata, run) in pending.items():
            if run.get("status") == "RUNNING":
                try:
                    counts = _counts(db, run["id"], source, resource)
                    runs.finish(run["id"], status="FAILED", records_received=counts["observed"],
                                records_inserted=counts["inserted"], records_updated=counts["updated"],
                                error_summary="CSV competence ingestion failed: " + type(exc).__name__)
                    db.commit()
                except Exception:
                    db.rollback()
        raise
    finally:
        for resource in locks:
            try:
                db.execute("SELECT pg_advisory_unlock(91627135, hashtext(%s))", (resource,))
            except Exception:
                db.rollback()
        if locks:
            db.commit()
        if own_connection:
            db.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--month", type=int, required=True)
    parser.add_argument("--uf", required=True)
    parser.add_argument("--resource-id", required=True, help="Identificador do recurso oficial OpenDataSUS")
    parser.add_argument("--member", help="Nome do CSV dentro de um ZIP (opcional se houver apenas um)")
    parser.add_argument("--encoding", choices=("utf-8-sig", "latin-1"))
    parser.add_argument("--delimiter", choices=(",", ";"))
    args = parser.parse_args()
    zipped = zipfile.is_zipfile(args.file)
    result = ingest_csv(args.file, year=args.year, month=args.month, uf=args.uf,
                        resource_id=args.resource_id,
                        encoding=args.encoding or ("latin-1" if zipped else "utf-8-sig"),
                        delimiter=args.delimiter or (";" if zipped else ","),
                        zip_member=args.member)
    print(json.dumps({"ingestion_run_id": result["id"], "status": result["status"],
                      "records_received": result["records_received"]}))


if __name__ == "__main__":
    main()
