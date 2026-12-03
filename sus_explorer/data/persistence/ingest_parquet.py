"""One CSV pass from an official ZIP into versioned Parquet partitions."""
from __future__ import annotations

import os
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .database import connect_ingest
from .ingest_csv import REQUIRED, UFS, _hash_file, _open_reader
from .repositories import IngestionRunRepository
from ..parquet_store import PartitionWriter, normalized


def _transform_chunk(rows: list[dict], selected: frozenset[str], period: str) -> list[tuple[str, dict]]:
    result = []
    for row in rows:
        uf = row.get("sg_uf_estabelecimento")
        if uf in selected:
            values = normalized(row, uf)
            if (values.get("dt_vacina") or "")[:7] != period:
                raise ValueError("Data de vacinação fora da competência selecionada")
            result.append((uf, values))
    return result


def ingest_parquet_many(path: Path, *, year: int, month: int, ufs: list[str], resource_id: str,
                        connection=None, progress=None, source_sha256: str | None = None,
                        batch_size: int = 1000) -> dict[str, dict]:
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
    digest = source_sha256 or _hash_file(path)
    own = connection is None
    db = connection or connect_ingest()
    runs = IngestionRunRepository(db)
    writers: dict[str, PartitionWriter] = {}
    result: dict[str, dict] = {}
    locks: list[str] = []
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
            published = metadata.get("parquet_path")
            if (latest and latest["status"] == "SUCCESS" and metadata.get("source_sha256") == digest
                    and published and Path(published).is_file()):
                result[uf] = latest
                continue
            writer = PartitionWriter(year, month, uf)
            writers[uf] = writer
        db.commit()
        if not writers:
            return result
        buffers = {uf: [] for uf in writers}
        seen = {uf: 0 for uf in writers}
        source_lines = 0
        selected_writers = frozenset(writers)
        period = f"{year:04d}-{month:02d}"

        def consume(transformed):
            for uf, values in transformed:
                buffers[uf].append(values)
                seen[uf] += 1
                if len(buffers[uf]) >= batch_size:
                    writers[uf].write(buffers[uf])
                    buffers[uf].clear()

        with _open_reader(path, encoding="latin-1", delimiter=";") as reader:
            fields = reader.fieldnames
            if not fields or len(fields) != len(set(fields)) or REQUIRED - set(fields):
                raise ValueError("CSV sem colunas obrigatórias ou com cabeçalhos duplicados")
            if workers == 1:
                for row in reader:
                    source_lines += 1
                    if None in row:
                        raise ValueError("Linha CSV possui mais colunas que o cabeçalho")
                    consume(_transform_chunk([row], selected_writers, period))
                    if progress and source_lines % 10000 == 0:
                        progress(source_lines)
            else:
                with ProcessPoolExecutor(max_workers=workers) as pool:
                    pending = deque()
                    chunk = []
                    for row in reader:
                        source_lines += 1
                        if None in row:
                            raise ValueError("Linha CSV possui mais colunas que o cabeçalho")
                        chunk.append(row)
                        if len(chunk) == 2000:
                            pending.append(pool.submit(_transform_chunk, chunk, selected_writers, period))
                            chunk = []
                            if len(pending) >= workers * 2:
                                consume(pending.popleft().result())
                        if progress and source_lines % 10000 == 0:
                            progress(source_lines)
                    if chunk:
                        pending.append(pool.submit(_transform_chunk, chunk, selected_writers, period))
                    while pending:
                        consume(pending.popleft().result())
        for uf, writer in writers.items():
            writer.write(buffers[uf])
        if _hash_file(path) != digest:
            raise ValueError("ZIP mudou durante a conversão")
        published_by_uf = {}
        for uf, writer in writers.items():
            published = writer.publish()
            if published["source_rows"] != seen[uf] or published["parquet_rows"] != seen[uf]:
                raise RuntimeError("Reconciliação Parquet inválida")
            published_by_uf[uf] = published
        with db.transaction():
            for uf, published in published_by_uf.items():
                partition = f"ano={year}/mes={month:02d}/uf={uf}"
                resource = f"{resource_id}/{partition}"
                metadata = {"partition": partition, "source_sha256": digest,
                            "storage": "parquet", "schema_version": 1,
                            "source_filename": path.name,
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
    except Exception:
        db.rollback()
        for writer in writers.values():
            writer.abort()
        for uf in writers:
            try:
                partition = f"ano={year}/mes={month:02d}/uf={uf}"
                resource = f"{resource_id}/{partition}"
                failed = runs.start(source="opendatasus-csv", resource_type="immunization",
                                    source_resource_id=resource, metadata={
                                        "partition": partition, "source_sha256": digest,
                                        "storage": "parquet", "source_filename": path.name})
                runs.finish(failed["id"], status="FAILED", records_received=0,
                            records_inserted=0, records_updated=0,
                            error_summary="Parquet ingestion failed before reconciliation")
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
