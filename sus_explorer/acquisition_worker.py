"""Single-process worker for persisted, explicitly authorized SI-PNI acquisition jobs."""
from __future__ import annotations

import os
import shutil
import socket
import time
from collections import defaultdict
from pathlib import Path

from .acquisition_jobs import AcquisitionJobs, ingest_jobs
from .data.remote.incremental_import import import_competence
from .data.persistence.ingest_parquet import ingest_parquet_many
from .data.remote.opendatasus_catalog import discover
from .historical_population import enqueue_next
from .operational_logging import JsonlRunLogger


class JobControlRequested(RuntimeError):
    def __init__(self, control: str):
        self.control = control
        super().__init__(control)


def _integer(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise RuntimeError(f"{name} inválido") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} fora do intervalo")
    return value


def _staging() -> Path:
    configured = os.getenv("ACQUISITION_STAGING_DIR", "/staging")
    path = Path(configured).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _targets(partitions: list[str]) -> dict[tuple[int, int], list[str]]:
    result: dict[tuple[int, int], list[str]] = defaultdict(list)
    for label in partitions:
        result[(int(label[4:8]), int(label[13:15]))].append(label[-2:])
    return {key: sorted(set(value)) for key, value in result.items()}


class AcquisitionWorker:
    def __init__(self, jobs: AcquisitionJobs, *, worker_id: str | None = None):
        self.jobs = jobs
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
        # A PostgreSQL import can legitimately hold one batch for minutes. The
        # callback below renews the lease between batches; the default also exceeds
        # the default long-ingestion statement timeout.
        self.lease_seconds = _integer("ACQUISITION_LEASE_SECONDS", 900, 10, 3600)
        self.minimum_free_gib = _integer("ACQUISITION_MIN_FREE_GIB", 8, 1, 1024)
        self.historical_discovery_seconds = _integer("HISTORICAL_POPULATION_DISCOVERY_SECONDS", 900, 30, 86400)
        self._next_historical_discovery_at = 0.0
        self.delete_after_success = os.getenv("ACQUISITION_DELETE_STAGING_AFTER_SUCCESS", "1") == "1"
        self.log = JsonlRunLogger("acquisition-worker")

    def _control(self, job_id) -> None:
        control = self.jobs.control(job_id)
        if control in {"PAUSE", "CANCEL"}:
            raise JobControlRequested(control)

    def run_once(self) -> bool:
        # This session-scoped lock is released automatically if the worker dies.
        # It keeps a mistaken Compose scale-out from downloading two national ZIPs
        # concurrently, while the job lease still permits recovery after failure.
        with self.jobs.connection.transaction():
            acquired = self.jobs.connection.execute(
                "SELECT pg_try_advisory_lock(91627136, 1) AS acquired"
            ).fetchone()["acquired"]
        if not acquired:
            return False
        try:
            self.jobs.cancel_queued()
            job = self.jobs.claim(worker_id=self.worker_id, lease_seconds=self.lease_seconds)
            if not job:
                # The explicit national-population authorization is gated by a
                # reconciled May/2026 benchmark.  The refiller enqueues only
                # one official resource; this worker will claim it on its next
                # loop, preserving one-ZIP-at-a-time storage bounds.
                if (os.getenv("HISTORICAL_POPULATION_ENABLED", "0") == "1"
                        and time.monotonic() >= self._next_historical_discovery_at):
                    self._next_historical_discovery_at = time.monotonic() + self.historical_discovery_seconds
                    try:
                        return enqueue_next(self.jobs) is not None
                    except Exception as exc:
                        self.log.exception("historical_population_refill_failed", exc)
                return False
            self._run(job)
            return True
        finally:
            with self.jobs.connection.transaction():
                self.jobs.connection.execute("SELECT pg_advisory_unlock(91627136, 1)")

    def _run(self, job: dict) -> None:
        job_id = job["id"]
        try:
            self._control(job_id)
            groups = _targets(job["partitions"])
            self.jobs.update(job_id, status="DISCOVERING_SOURCE", lease_seconds=self.lease_seconds)
            manifest = discover(sorted({year for year, _ in groups}), check_files=True)
            if manifest["errors"]:
                raise RuntimeError("Catálogo oficial indisponível para uma ou mais competências")
            entries = {(item["year"], item["month"]): item for item in manifest["competences"]}
            selected = []
            for key in groups:
                entry = entries.get(key)
                if not entry or entry.get("state") != "available" or not isinstance(entry.get("content_length"), int):
                    raise RuntimeError("Competência oficial indisponível ou sem tamanho verificável")
                selected.append(entry)
            expected = sum(entry["content_length"] for entry in selected)
            staging = _staging()
            free = shutil.disk_usage(staging).free
            largest = max(entry["content_length"] for entry in selected)
            # A download uses one .part and atomically renames it to the final
            # ZIP; no extracted CSV, or duplicate complete ZIP, is created.
            # Retaining sources needs all selected ZIPs; cleanup needs only the
            # largest current ZIP.
            source_reserve = largest if self.delete_after_success else expected
            required = source_reserve + self.minimum_free_gib * 1024 ** 3
            if free < required:
                raise RuntimeError("Espaço insuficiente no staging para ZIP, parcial e margem operacional")
            metadata = {"catalog_checked_at": manifest["checked_at"], "resources": [
                {key: entry.get(key) for key in ("year", "month", "resource_id", "url", "content_length", "etag", "last_modified")}
                for entry in selected
            ]}
            self.jobs.update(job_id, status="DOWNLOADING", lease_seconds=self.lease_seconds,
                             expected_bytes=expected, source_metadata=metadata)
            completed_bytes = 0
            # A recovered job must not move persisted progress backwards.
            processed = int(job.get("records_processed") or 0)
            persisted = int(job.get("records_persisted") or 0)
            checkpoints = dict(job.get("checkpoints") or {})
            for entry in selected:
                self._control(job_id)
                size = entry["content_length"]
                competence_key = f"{entry['year']}-{entry['month']:02d}"
                if checkpoints.get(competence_key, {}).get("complete"):
                    completed_bytes += size
                    continue
                last_progress = -16 * 1024 * 1024
                source_rows_current = 0

                def download_progress(received, total, *, completed=completed_bytes):
                    nonlocal last_progress
                    self._control(job_id)
                    if received < total and received - last_progress < 16 * 1024 * 1024:
                        return
                    last_progress = received
                    self.jobs.update(job_id, status="DOWNLOADING", lease_seconds=self.lease_seconds,
                                     bytes_received=completed + received)

                def before_partition(uf):
                    self._control(job_id)
                    self.jobs.update(job_id, status="IMPORTING", lease_seconds=self.lease_seconds,
                                     bytes_received=completed_bytes + size,
                                     records_processed=processed, records_persisted=persisted,
                                     checkpoints=checkpoints)

                def ingestion_progress(rows_seen):
                    nonlocal source_rows_current
                    source_rows_current = rows_seen
                    # Rows are counted during the CSV pass. Persisted rows stay
                    # at the last committed value until reconciliation succeeds.
                    self._control(job_id)
                    self.jobs.update(job_id, status="IMPORTING", lease_seconds=self.lease_seconds,
                                     bytes_received=completed_bytes + size,
                                     records_processed=processed + rows_seen,
                                     records_persisted=persisted, checkpoints=checkpoints)

                def partition_completed(uf, result, checkpoint):
                    nonlocal processed, persisted
                    persisted += result["records_inserted"] + result["records_updated"]
                    checkpoints[competence_key] = checkpoint
                    self.jobs.update(job_id, status="IMPORTING", lease_seconds=self.lease_seconds,
                                     bytes_received=completed_bytes + size,
                                     records_processed=processed + source_rows_current,
                                     records_persisted=persisted,
                                     checkpoints=checkpoints)

                checkpoint = import_competence(
                    entry, staging, ufs=groups[(entry["year"], entry["month"])],
                    ingest=ingest_parquet_many,
                    delete_after_success=self.delete_after_success, download_progress=download_progress,
                    before_partition=before_partition, partition_completed=partition_completed,
                    ingestion_progress=ingestion_progress,
                )
                checkpoints[competence_key] = checkpoint
                processed += source_rows_current
                completed_bytes += size
            self.jobs.update(job_id, status="VALIDATING", lease_seconds=self.lease_seconds,
                             bytes_received=completed_bytes, records_processed=processed,
                             records_persisted=persisted, checkpoints=checkpoints)
            self.jobs.update(job_id, status="RECONCILING", lease_seconds=self.lease_seconds,
                             bytes_received=completed_bytes, records_processed=processed,
                             records_persisted=persisted, checkpoints=checkpoints)
            self._control(job_id)
            self.jobs.update(job_id, status="SUCCESS", bytes_received=completed_bytes,
                             records_processed=processed, records_persisted=persisted,
                             checkpoints=checkpoints)
            self.log.event("acquisition_job_success", job_id=str(job_id), partitions=job["partitions"],
                           records_processed=processed, records_persisted=persisted)
        except JobControlRequested as exc:
            status = "PAUSED" if exc.control == "PAUSE" else "CANCELLED"
            self.jobs.update(job_id, status=status, error_summary=None)
            self.log.event("acquisition_job_controlled", job_id=str(job_id), status=status)
        except Exception as exc:
            self.jobs.update(job_id, status="FAILED", error_summary=type(exc).__name__)
            self.log.exception("acquisition_job_failed", exc, job_id=str(job_id))


def main() -> None:
    poll_seconds = _integer("ACQUISITION_POLL_SECONDS", 3, 1, 60)
    # National ZIPs are intentionally processed one job at a time.
    _integer("ACQUISITION_MAX_CONCURRENT_JOBS", 1, 1, 1)
    jobs, connection = ingest_jobs()
    worker = AcquisitionWorker(jobs)
    try:
        while True:
            if not worker.run_once():
                time.sleep(poll_seconds)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
