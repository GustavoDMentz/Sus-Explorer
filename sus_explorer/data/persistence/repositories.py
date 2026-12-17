"""Transactional PostgreSQL operations for operational DATASUS persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from psycopg.types.json import Jsonb

from .operational_events import event
from .validation import (
    METADATA_MAX_BYTES,
    RESOURCE_TYPE_MAX_CHARS,
    SOURCE_MAX_CHARS,
    SOURCE_RESOURCE_ID_MAX_CHARS,
    sanitize_error_summary,
    validate_json_object,
    validate_text,
)


def _one(connection, query: str, values: tuple | list = ()) -> dict | None:
    with connection.cursor() as cursor:
        cursor.execute(query, values)
        return cursor.fetchone()


def _all(connection, query: str, values: tuple | list = ()) -> list[dict]:
    with connection.cursor() as cursor:
        cursor.execute(query, values)
        return cursor.fetchall()


class IngestionRunRepository:
    def __init__(self, connection):
        self.connection = connection

    def start(
        self,
        *,
        source: str,
        resource_type: str,
        source_resource_id: str,
        metadata: dict | None = None,
    ) -> dict:
        source = validate_text("source", source, max_chars=SOURCE_MAX_CHARS, required=True)
        resource_type = validate_text(
            "resource_type", resource_type, max_chars=RESOURCE_TYPE_MAX_CHARS, required=True
        )
        source_resource_id = validate_text(
            "source_resource_id",
            source_resource_id,
            max_chars=SOURCE_RESOURCE_ID_MAX_CHARS,
            required=True,
        )
        metadata = validate_json_object(
            "metadata", metadata or {}, max_bytes=METADATA_MAX_BYTES
        )
        row = _one(
            self.connection,
            """
            INSERT INTO datasus_ingestion_runs
                (source, resource_type, source_resource_id, metadata)
            VALUES (%s, %s, %s, %s) RETURNING *
            """,
            (source, resource_type, source_resource_id, Jsonb(metadata or {})),
        )
        event("postgres_ingestion_started", ingestion_run_id=row["id"])
        return row

    def finish(
        self,
        run_id: int,
        *,
        status: str,
        records_received: int,
        records_inserted: int,
        records_updated: int,
        error_summary: str | None = None,
    ) -> dict:
        """Atomically freeze a run after serializing against record writers."""
        if status not in {"SUCCESS", "PARTIAL", "FAILED"}:
            raise ValueError("Invalid terminal ingestion status")
        error_summary = sanitize_error_summary(error_summary)
        with self.connection.transaction():
            run = _one(
                self.connection,
                "SELECT * FROM datasus_ingestion_runs WHERE id = %s FOR UPDATE",
                (run_id,),
            )
            if run is None or run["status"] != "RUNNING":
                raise ValueError("Ingestion run not found or already finished")
            parquet_direct = bool((run.get("metadata") or {}).get("storage") == "parquet")
            # Row-level observations belong to the phase-2 tables (ADR-0001), removed by
            # migration 020 when empty; Parquet runs are reconciled against the files instead.
            observed = 0 if parquet_direct else _one(
                self.connection,
                """
                SELECT count(*) AS count
                FROM datasus_raw_record_observations
                WHERE ingestion_run_id = %s
                """,
                (run_id,),
            )["count"]
            if observed > records_received:
                raise ValueError("records_received cannot be below observed records")
            if status == "SUCCESS" and not parquet_direct and observed != records_received:
                # A partial or inflated load must never look complete to the executor.
                raise ValueError("SUCCESS requires records_received to equal observed records")
            result = _one(
                self.connection,
                """
                UPDATE datasus_ingestion_runs
                SET status = %s, finished_at = clock_timestamp(),
                    records_received = %s, records_inserted = %s,
                    records_updated = %s, error_summary = %s
                WHERE id = %s AND status = 'RUNNING' RETURNING *
                """,
                (
                    status,
                    records_received,
                    records_inserted,
                    records_updated,
                    error_summary,
                    run_id,
                ),
            )
        event(
            "postgres_ingestion_finished",
            ingestion_run_id=run_id,
            status=status,
            records_received=records_received,
            records_inserted=records_inserted,
            records_updated=records_updated,
        )
        return result


@dataclass(frozen=True)
class ImmunizationProjection:
    vaccine_code: str | None = None
    dose_code: str | None = None
    application_date: date | None = None
    establishment_municipality_code: str | None = None
    establishment_uf: str | None = None
