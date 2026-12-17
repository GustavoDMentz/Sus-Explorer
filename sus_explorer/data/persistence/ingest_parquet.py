"""One local CSV pass into versioned Parquet partitions."""
from __future__ import annotations

import os
import gzip
import hashlib
import json
import uuid
from collections import Counter, deque
import multiprocessing
import signal
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .database import connect_ingest
from ..csv_source import UFS, hash_file, open_reader
from .repositories import IngestionRunRepository
from ..parquet_store import PartitionWriter, cell_key_secret, normalized, published_path, root


def _source_tail(path: Path) -> tuple[int | None, bytes, int]:
    """Ignore zero padding after a truncated final row, retaining that row for audit."""
    size = path.stat().st_size
    with path.open("rb") as stream:
        stream.seek(size - 1)
        if stream.read(1) != b"\0":
            return None, b"", 0
        position = size
        while position:
            length = min(position, 8 * 1024 * 1024)
            position -= length
            stream.seek(position)
            block = stream.read(length)
            last = len(block.rstrip(b"\0")) - 1
            if last >= 0:
                data_end = position + last + 1
                break
        else:
            raise ValueError("CSV contém apenas bytes NUL")
        if block[last] == 10:
            return data_end, b"", size - data_end
        position = data_end
        while position:
            length = min(position, 1024 * 1024)
            position -= length
            stream.seek(position)
            block = stream.read(length)
            newline = block.rfind(b"\n")
            if newline >= 0:
                valid_end = position + newline + 1
                if data_end - valid_end > 1024 * 1024:
                    raise ValueError("Fragmento final excede o limite de auditoria")
                stream.seek(valid_end)
                return valid_end, stream.read(data_end - valid_end), size - data_end
        raise ValueError("CSV sem linha completa")


def _rejection(reason: str, line: int, row: dict) -> dict:
    """What is kept about a rejected row: enough to find it in the source, no content."""
    key = row.get("co_documento")
    return {"reason": reason, "line": line,
            "record_sha256": hashlib.sha256(key.encode("utf-8")).hexdigest() if key else None}


def _open_private(path: Path):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(descriptor, "wb")


def _competence_end(year: int, month: int) -> str:
    """First day after the competence month, ISO formatted."""
    return f"{year + (month == 12):04d}-{month % 12 + 1:02d}-01"


def _die_with_parent(parent: int) -> None:
    """Pool initializer: end this worker as soon as the importer is gone."""
    try:  # Linux: the kernel kills the worker when its parent dies.
        import ctypes
        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass
    if os.getppid() != parent:  # died before prctl took effect
        os._exit(1)

    def watch() -> None:  # portable fallback
        while os.getppid() == parent:
            time.sleep(1)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


def worker_pool(workers: int) -> ProcessPoolExecutor:
    """Transformation workers that cannot outlive the importer (SW-16).

    After the importer was killed, forked workers kept the inherited database
    socket (and so the advisory lock) and blocked forever on the pool's pipes,
    whose ends every worker also holds. Spawned workers do not inherit the
    socket, and the initializer ends each worker when its parent goes away.
    """
    return ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                               initializer=_die_with_parent, initargs=(os.getpid(),))


def _transform_chunk(rows: list[tuple[int, dict]], selected: frozenset[str],
                     competence: tuple[str, str] | None = None):
    """``competence`` is (first day, first day after) of the competence month.

    A file of month M holds doses applied in M and late records of earlier months,
    never doses applied after M: such rows are rejected, and the caller checks that
    the file has records applied in M at all.
    """
    in_month = 0
    result = []
    rejected = Counter()
    rejected_rows = []
    out_of_scope = 0
    for line, row in rows:
        uf = row.get("sg_uf_estabelecimento")
        if not uf:
            rejected["missing_uf"] += 1
            rejected_rows.append(_rejection("missing_uf", line, row))
            continue
        if uf not in UFS:
            rejected["invalid_uf"] += 1
            rejected_rows.append(_rejection("invalid_uf", line, row))
            continue
        if uf in selected:
            try:
                values = normalized(row, uf)
            except ValueError as exc:
                rejected[str(exc)] += 1
                rejected_rows.append(_rejection(str(exc), line, row))
                continue
            applied = (values.get("dt_vacina") or "")[:10]
            if competence and applied >= competence[1]:
                reason = "dt_vacina posterior à competência"
                rejected[reason] += 1
                rejected_rows.append(_rejection(reason, line, row))
                continue
            in_month += bool(competence and applied >= competence[0])
            result.append((uf, values))
        else:
            out_of_scope += 1
    return result, rejected, out_of_scope, rejected_rows, in_month


def ingest_parquet_many(path: Path, *, year: int, month: int, ufs: list[str], resource_id: str,
                        connection=None, progress=None, source_sha256: str | None = None,
                        batch_size: int = 1000, force: bool = False,
                        require_nonempty: bool = False,
                        source_origin: str = "operator_declared",
                        source_verification: dict | None = None) -> dict[str, dict]:
    selected = sorted(set(ufs))
    if (not selected or any(uf not in UFS for uf in selected) or
            type(year) is not int or not 2020 <= year <= 2100 or
            type(month) is not int or not 1 <= month <= 12 or
            not resource_id or len(resource_id) > 300 or any(c.isspace() for c in resource_id) or
            not 1 <= batch_size <= 10000):
        raise ValueError("Parâmetros de ingestão Parquet inválidos")
    path = path.resolve(strict=True)
    workers = int(os.getenv("ETL_TRANSFORM_WORKERS", "2"))
    if not 1 <= workers <= 6:
        raise ValueError("ETL_TRANSFORM_WORKERS deve estar entre 1 e 6")
    cell_key_secret()  # create it once here, before the workers start
    digest = source_sha256 or hash_file(path)
    valid_end, partial_tail, padding_bytes = _source_tail(path)
    own = connection is None
    db = connection or connect_ingest()
    runs = IngestionRunRepository(db)
    writers: dict[str, PartitionWriter] = {}
    result: dict[str, dict] = {}
    locks: list[str] = []
    rejected = Counter()
    rejection_work = None
    rejection_path = None
    try:
        for uf in selected:
            partition = f"ano={year}/mes={month:02d}/uf={uf}"
            resource = f"{resource_id}/{partition}"
            acquired = db.execute("SELECT pg_try_advisory_lock(91627135, hashtext(%s)) AS acquired",
                                  (resource,)).fetchone()["acquired"]
            if not acquired:
                raise RuntimeError("Outra ingestão ocupa uma partição da competência")
            locks.append(resource)
            for orphan in db.execute("""SELECT id FROM datasus_ingestion_runs
                    WHERE source='opendatasus-csv' AND resource_type='immunization'
                      AND source_resource_id=%s AND status='RUNNING'""", (resource,)).fetchall():
                runs.finish(orphan["id"], status="FAILED", records_received=0,
                            records_inserted=0, records_updated=0,
                            error_summary="Importer stopped before Parquet publication")
            latest = db.execute("""SELECT * FROM datasus_ingestion_runs
                    WHERE source='opendatasus-csv' AND resource_type='immunization'
                      AND source_resource_id=%s ORDER BY id DESC LIMIT 1""", (resource,)).fetchone()
            metadata = (latest or {}).get("metadata") or {}
            # A publication without its own hash, or that no longer matches it,
            # is rebuilt instead of reused.
            if (not force and latest and latest["status"] == "SUCCESS" and metadata.get("source_sha256") == digest
                    and metadata.get("parquet_sha256") and published_path(metadata) is not None):
                result[uf] = latest
                continue
            writer = PartitionWriter(year, month, uf)
            writers[uf] = writer
        db.commit()
        if not writers:
            return result
        buffers = {uf: [] for uf in writers}
        seen = {uf: 0 for uf in writers}
        source_lines = int(bool(partial_tail))
        if partial_tail:
            rejected["truncated_final_row"] += 1
        out_of_scope = 0
        selected_writers = frozenset(writers)
        period = f"{year:04d}-{month:02d}"
        rejection_dir = root() / ".rejected"
        rejection_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        rejection_work = rejection_dir / f".{period}-{uuid.uuid4()}.jsonl.gz"
        rejection_path = rejection_dir / f"{period}-{uuid.uuid4()}.jsonl.gz"

        competence = (f"{year:04d}-{month:02d}-01", _competence_end(year, month))
        in_month = 0

        def consume(transformed, rejection_stream):
            nonlocal out_of_scope, in_month
            accepted, errors, skipped, invalid, applied_in_month = transformed
            in_month += applied_in_month
            rejected.update(errors)
            out_of_scope += skipped
            for entry in invalid:
                rejection_stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            for uf, values in accepted:
                buffers[uf].append(values)
                seen[uf] += 1
                if len(buffers[uf]) >= batch_size:
                    writers[uf].write(buffers[uf])
                    buffers[uf].clear()

        with _open_private(rejection_work) as raw_stream, \
                gzip.open(raw_stream, "wt", encoding="utf-8") as rejection_stream, \
                open_reader(path, end_offset=valid_end) as reader:
            if partial_tail:
                rejection_stream.write(json.dumps({"reason": "truncated_final_row",
                                                   "fragment_bytes": len(partial_tail),
                                                   "fragment_sha256": hashlib.sha256(partial_tail).hexdigest(),
                                                   "trailing_nul_bytes": padding_bytes}) + "\n")
            if workers == 1:
                for row in reader:
                    source_lines += 1
                    if None in row:
                        rejected["extra_columns"] += 1
                        rejection_stream.write(json.dumps(
                            _rejection("extra_columns", reader.line_num, row), ensure_ascii=False) + "\n")
                        continue
                    consume(_transform_chunk([(reader.line_num, row)], selected_writers, competence), rejection_stream)
                    if progress and source_lines % 10000 == 0:
                        progress(source_lines)
            else:
                with worker_pool(workers) as pool:
                    pending = deque()
                    chunk = []
                    for row in reader:
                        source_lines += 1
                        if None in row:
                            rejected["extra_columns"] += 1
                            rejection_stream.write(json.dumps(
                                _rejection("extra_columns", reader.line_num, row), ensure_ascii=False) + "\n")
                            continue
                        chunk.append((reader.line_num, row))
                        if len(chunk) == 2000:
                            pending.append(pool.submit(_transform_chunk, chunk, selected_writers, competence))
                            chunk = []
                            if len(pending) >= workers * 2:
                                consume(pending.popleft().result(), rejection_stream)
                        if progress and source_lines % 10000 == 0:
                            progress(source_lines)
                    if chunk:
                        pending.append(pool.submit(_transform_chunk, chunk, selected_writers, competence))
                    while pending:
                        consume(pending.popleft().result(), rejection_stream)
        for uf, writer in writers.items():
            writer.write(buffers[uf])
        if source_lines != sum(seen.values()) + sum(rejected.values()) + out_of_scope:
            raise RuntimeError("Reconciliação das linhas do CSV inválida")
        if sum(seen.values()) and not in_month:
            raise ValueError("Nenhum registro aplicado na competência informada; "
                             "o arquivo não corresponde a ela")
        if require_nonempty and any(count == 0 for count in seen.values()):
            raise ValueError("CSV não contém registros para todas as UFs selecionadas")
        if hash_file(path) != digest:
            raise ValueError("Arquivo CSV mudou durante a conversão")
        published_by_uf = {}
        for uf, writer in writers.items():
            published = writer.publish()
            if published["source_rows"] != seen[uf] or published["parquet_rows"] != seen[uf]:
                raise RuntimeError("Reconciliação Parquet inválida")
            published_by_uf[uf] = published
        os.replace(rejection_work, rejection_path)
        with db.transaction():
            for uf, published in published_by_uf.items():
                partition = f"ano={year}/mes={month:02d}/uf={uf}"
                resource = f"{resource_id}/{partition}"
                metadata = {"partition": partition, "source_sha256": digest,
                            "storage": "parquet", "schema_version": 1,
                            "source_origin": source_origin,
                            "source_verification": source_verification or {"method": "none"},
                            "competence_rows_applied_in_month": in_month,
                            "source_filename": path.name,
                            "source_csv_rows": source_lines,
                            "source_rejected_rows": sum(rejected.values()),
                            "source_rejection_reasons": dict(rejected),
                            "source_rejections_path": str(rejection_path),
                            "source_trailing_nul_bytes": padding_bytes,
                            "out_of_scope_rows": out_of_scope,
                            "snapshot_id": f"{resource}@{digest[:16]}", **published}
                run = runs.start(source="opendatasus-csv", resource_type="immunization",
                                 source_resource_id=resource, metadata=metadata)
                result[uf] = runs.finish(run["id"], status="SUCCESS",
                                         records_received=seen[uf], records_inserted=seen[uf],
                                         records_updated=0)
                result[uf].update(published)
        if progress:
            progress(source_lines)
        return result
    except Exception as exc:
        db.rollback()
        rejected["duplicate_record_key"] += sum(
            getattr(writer, "duplicates_found", 0) for writer in writers.values())
        for writer in writers.values():
            writer.abort()
        failed_rejections = None
        if rejection_work is not None and rejection_work.exists():
            failed_rejections = rejection_work.with_name(rejection_work.name + ".failed")
            os.replace(rejection_work, failed_rejections)
        elif rejection_path is not None and rejection_path.exists():
            failed_rejections = rejection_path.with_name(rejection_path.name + ".failed")
            os.replace(rejection_path, failed_rejections)
        for uf in writers:
            try:
                partition = f"ano={year}/mes={month:02d}/uf={uf}"
                resource = f"{resource_id}/{partition}"
                failed = runs.start(source="opendatasus-csv", resource_type="immunization",
                                    source_resource_id=resource, metadata={
                                        "partition": partition, "source_sha256": digest,
                                        "storage": "parquet", "source_filename": path.name,
                                        "source_rejections_path": str(failed_rejections) if failed_rejections else None,
                                        "rejected_rows": sum(rejected.values()),
                                        "rejection_reasons": dict(rejected)})
                runs.finish(failed["id"], status="FAILED", records_received=0,
                            records_inserted=0, records_updated=0,
                            error_summary=str(exc)[:500] if isinstance(exc, ValueError)
                            else "Parquet ingestion failed before reconciliation")
                db.commit()
            except Exception:
                db.rollback()
        raise
    finally:
        for resource in locks:
            try:
                db.execute("SELECT pg_advisory_unlock(91627135, hashtext(%s))", (resource,))
                db.commit()
            except Exception:
                db.rollback()
        if own:
            db.close()
