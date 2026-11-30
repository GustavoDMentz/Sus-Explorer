"""Persistent acquisition-job boundary shared by the read app and ingest worker."""
from __future__ import annotations

import hashlib
import json
import re
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from .data.persistence.database import connect_ingest, connect_reader


PARTITION = re.compile(r"^ano=(20[2-9][0-9])/mes=(0[1-9]|1[0-2])/uf=[A-Z]{2}$")
CONTROL = {"PAUSE", "RESUME", "CANCEL"}
TERMINAL = {"SUCCESS", "FAILED", "CANCELLED"}


def _partitions(values: list[str]) -> list[str]:
    # One year x 27 UFs is a legitimate explicit regional request. The bound
    # limits malformed UI payloads without preventing a full-year selection.
    if not isinstance(values, list) or not 1 <= len(values) <= 366:
        raise ValueError("Partições de aquisição inválidas")
    if any(not isinstance(item, str) or not PARTITION.fullmatch(item) for item in values):
        raise ValueError("Partições de aquisição inválidas")
    return sorted(set(values))


def request_key(partitions: list[str]) -> str:
    canonical = json.dumps({"source": "opendatasus_csv", "partitions": _partitions(partitions)},
                           separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AcquisitionJobs:
    def __init__(self, connection):
        self.connection = connection

    def create_or_get(self, partitions: list[str]) -> dict:
        partitions = _partitions(partitions)
        key = request_key(partitions)
        with self.connection.transaction():
            current = self.connection.execute(
                """SELECT * FROM acquisition_jobs WHERE request_key=%s
                   AND status NOT IN ('SUCCESS','FAILED','CANCELLED') ORDER BY created_at DESC LIMIT 1""", (key,)
            ).fetchone()
            if current:
                return current
            job_id = uuid4()
            created = self.connection.execute(
                """INSERT INTO acquisition_jobs (id, request_key, source, partitions)
                   VALUES (%s,%s,'opendatasus_csv',%s)
                   ON CONFLICT DO NOTHING RETURNING *""",
                (job_id, key, Jsonb(partitions)),
            ).fetchone()
            if created:
                return created
            # A concurrent UI request may have inserted this same active request
            # between the initial lookup and INSERT.
            existing = self.connection.execute(
                """SELECT * FROM acquisition_jobs WHERE request_key=%s
                   AND status NOT IN ('SUCCESS','FAILED','CANCELLED')
                   ORDER BY created_at DESC LIMIT 1""", (key,)
            ).fetchone()
            if existing is None:
                raise RuntimeError("Não foi possível localizar o job concorrente")
            return existing

    def list(self, *, limit: int = 50) -> list[dict]:
        if not 1 <= limit <= 200:
            raise ValueError("Limite de jobs inválido")
        return self.connection.execute(
            "SELECT * FROM acquisition_jobs ORDER BY created_at DESC LIMIT %s", (limit,)
        ).fetchall()

    def request_control(self, job_id: str, control: str) -> dict | None:
        if control not in CONTROL:
            raise ValueError("Controle de job inválido")
        try:
            parsed = UUID(job_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("Identificador de job inválido") from exc
        return self.connection.execute(
            """UPDATE acquisition_jobs SET control_requested=%s, updated_at=clock_timestamp()
               WHERE id=%s AND status NOT IN ('SUCCESS','FAILED','CANCELLED') RETURNING *""",
            (control, parsed),
        ).fetchone()

    def claim(self, *, worker_id: str, lease_seconds: int) -> dict | None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", worker_id) or not 10 <= lease_seconds <= 3600:
            raise ValueError("Configuração de worker inválida")
        with self.connection.transaction():
            return self.connection.execute(
                """WITH candidate AS (
                     SELECT id FROM acquisition_jobs
                     WHERE (status='QUEUED' AND control_requested <> 'CANCEL')
                        OR (status='PAUSED' AND control_requested='RESUME')
                        OR (status IN ('DISCOVERING_SOURCE','DOWNLOADING','VALIDATING','IMPORTING','RECONCILING')
                            AND lease_expires_at < clock_timestamp())
                     ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1
                   )
                   UPDATE acquisition_jobs j
                   SET status='DISCOVERING_SOURCE', control_requested='NONE',
                       worker_id=%s, attempts=attempts+1,
                       started_at=coalesce(started_at, clock_timestamp()), updated_at=clock_timestamp(),
                       lease_expires_at=clock_timestamp() + (%s * interval '1 second'), error_summary=NULL
                   FROM candidate WHERE j.id=candidate.id RETURNING j.*""",
                (worker_id, lease_seconds),
            ).fetchone()

    def cancel_queued(self) -> int:
        with self.connection.transaction():
            result = self.connection.execute(
                """UPDATE acquisition_jobs SET status='CANCELLED', finished_at=clock_timestamp(),
                   updated_at=clock_timestamp(), lease_expires_at=NULL
                   WHERE status IN ('QUEUED','PAUSED') AND control_requested='CANCEL'"""
            )
            return result.rowcount

    def update(self, job_id, *, status: str, lease_seconds: int | None = None,
               expected_bytes: int | None = None, bytes_received: int | None = None,
               records_processed: int | None = None, records_persisted: int | None = None,
               source_metadata: dict | None = None, checkpoints: dict | None = None,
               error_summary: str | None = None) -> dict:
        if status not in {'DISCOVERING_SOURCE','DOWNLOADING','VALIDATING','IMPORTING','RECONCILING','PAUSED','SUCCESS','FAILED','CANCELLED'}:
            raise ValueError("Estado de job inválido")
        updates = ["status=%s", "updated_at=clock_timestamp()"]
        values: list[object] = [status]
        for column, value in (("expected_bytes", expected_bytes), ("bytes_received", bytes_received),
                              ("records_processed", records_processed), ("records_persisted", records_persisted)):
            if value is not None:
                if value < 0:
                    raise ValueError("Contador de job inválido")
                updates.append(column + "=%s")
                values.append(value)
        for column, value in (("source_metadata", source_metadata), ("checkpoints", checkpoints)):
            if value is not None:
                updates.append(column + "=%s")
                values.append(Jsonb(value))
        if error_summary is not None:
            updates.append("error_summary=%s")
            values.append(error_summary[:2048])
        if status in TERMINAL:
            updates.extend(["finished_at=clock_timestamp()", "lease_expires_at=NULL"])
        elif status == "PAUSED":
            updates.append("lease_expires_at=NULL")
        elif lease_seconds is not None:
            updates.append("lease_expires_at=clock_timestamp() + (%s * interval '1 second')")
            values.append(lease_seconds)
        values.append(job_id)
        with self.connection.transaction():
            return self.connection.execute(
                "UPDATE acquisition_jobs SET " + ", ".join(updates) + " WHERE id=%s RETURNING *", values
            ).fetchone()

    def control(self, job_id) -> str:
        with self.connection.transaction():
            row = self.connection.execute("SELECT control_requested FROM acquisition_jobs WHERE id=%s", (job_id,)).fetchone()
            return row["control_requested"] if row else "CANCEL"


def create_job(partitions: list[str]) -> dict:
    with connect_reader() as db:
        return AcquisitionJobs(db).create_or_get(partitions)


def list_jobs(*, limit: int = 50) -> list[dict]:
    with connect_reader() as db:
        return AcquisitionJobs(db).list(limit=limit)


def request_job_control(job_id: str, control: str) -> dict | None:
    with connect_reader() as db:
        with db.transaction():
            return AcquisitionJobs(db).request_control(job_id, control)


def ingest_jobs() -> tuple[AcquisitionJobs, object]:
    db = connect_ingest()
    return AcquisitionJobs(db), db
