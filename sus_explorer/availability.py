"""Separate local Parquet publication from official catalogue metadata."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import time
import re
import logging
from typing import Callable

from .data.remote.opendatasus_catalog import discover
from .data.parquet_store import published_path, stat_signature
from .data.csv_source import UFS
import pyarrow.parquet as pq
from .data.parquet_store import LEGACY_COLUMNS, SCHEMA

logger = logging.getLogger(__name__)

_CATALOGUE_TTL_SECONDS = 900
_catalogue_cache: dict[int, tuple[float, dict]] = {}


LOCAL_ACQUIRED = "Dados disponíveis e reconciliados"
LOCAL_PARTIAL = "Dados processados parcialmente"
LOCAL_RUNNING = "Ingestão em andamento"
LOCAL_FAILED = "Falha de processamento"
LOCAL_MISSING = "Dados não processados"
LOCAL_UNVERIFIED = "Integridade não comprovada: reimporte a competência"
LOCAL_INTEGRITY_FAILED = "Arquivo publicado divergente ou ausente"
_PARTITION = re.compile(r"^ano=(\d{4})/mes=(\d{2})/uf=([A-Z]{2})$")


def published_partitions(*, connect_db, labels: list[str] | None = None) -> dict[str, dict]:
    """Return only reconciled ingestion runs backed by committed Parquet files."""
    filter_sql = " AND metadata->>'partition'=ANY(%s)" if labels is not None else ""
    with connect_db() as db:
        records = db.execute("""SELECT id, status, records_received, records_inserted,
                finished_at, metadata FROM datasus_ingestion_runs
                WHERE source='opendatasus-csv' AND resource_type='immunization'
                  AND status='SUCCESS' AND metadata->>'storage'='parquet'"""
                + filter_sql + " ORDER BY id DESC", (labels,) if labels is not None else ()).fetchall()
    published = {}
    for record in records:
        metadata = record.get("metadata") or {}
        label = metadata.get("partition")
        match = _PARTITION.fullmatch(label) if isinstance(label, str) else None
        if not match or label in published:
            continue
        year, month, uf = int(match[1]), int(match[2]), match[3]
        if not 1 <= month <= 12 or uf not in UFS:
            continue
        path = _reconciled_path(record)
        if path is None:
            logger.warning("parquet_publication_unavailable partition=%s", label)
            continue
        try:
            parquet = pq.ParquetFile(path)
            if (parquet.metadata.num_rows != record["records_inserted"]
                    or set(parquet.schema_arrow.names) not in (set(SCHEMA.names), set(LEGACY_COLUMNS))):
                logger.warning("parquet_publication_mismatch partition=%s", label)
                continue
        except (OSError, ValueError) as exc:
            logger.warning("parquet_publication_read_failed partition=%s error_type=%s",
                           label, type(exc).__name__)
            continue
        published[label] = {"year": year, "month": month, "uf": uf,
                            "rows": record["records_inserted"],
                            "path": path, "finished_at": record["finished_at"],
                            "source_sha256": metadata.get("source_sha256"),
                            "parquet_sha256": metadata.get("parquet_sha256"),
                            "source_origin": metadata.get("source_origin") or "operator_declared",
                            "source_etag": (metadata.get("source_verification") or {}).get("etag"),
                            "source_content_length": (metadata.get("source_verification") or {}).get("content_length"),
                            "signature": stat_signature(path)}
    logger.info("parquet_publications_recognized count=%s competences=%s",
                len(published), len({(p["year"], p["month"]) for p in published.values()}))
    return published


def local_publications() -> dict[str, dict]:
    """Published partitions read with the application's reader profile."""
    from .data.persistence.database import connect_reader
    return published_partitions(connect_db=connect_reader)


def availability_report(**kwargs) -> dict:
    """inspect_availability with the application's reader profile."""
    from .data.persistence.database import connect_reader
    return inspect_availability(connect_db=connect_reader, **kwargs)


def official_status(entry: dict | None, *, catalogue_ok: bool) -> tuple[str, dict]:
    """Convert official catalogue/HEAD observations without claiming coverage by UF."""
    if not catalogue_ok:
        return "Fonte temporariamente indisponível", {}
    if entry is None:
        return "Recurso não localizado", {}
    status = entry.get("http_status")
    if entry.get("state") == "available":
        return "Recurso oficial localizado", entry
    if isinstance(status, int) and status in (404, 410):
        return "Recurso não localizado", entry
    return "Disponibilidade desconhecida", entry


REVISION_UNCHANGED = "Igual ao arquivo importado"
REVISION_CHANGED = "Revisado pela fonte depois da importação: reimporte"
REVISION_NEWER = "Fonte atualizada depois da importação (arquivo não conferido)"
REVISION_UNKNOWN = "Sem identidade oficial registrada na importação"


def source_revision(publication: dict | None, entry: dict | None) -> str | None:
    """Has the official file changed since this competence was imported? (SW-18)

    The Ministry republishes old months. With the ETag and size recorded at import
    (``--source-zip`` or ``acquire``) the answer is exact; otherwise only the dates
    can be compared, and the answer says so.
    """
    if not publication or not entry:
        return None
    if publication.get("source_etag"):
        same = (publication["source_etag"] == entry.get("etag")
                and publication.get("source_content_length") == entry.get("content_length"))
        return REVISION_UNCHANGED if same else REVISION_CHANGED
    imported, updated = publication.get("finished_at"), entry.get("last_modified")
    try:
        if isinstance(imported, datetime) and updated and parsedate_to_datetime(updated) > imported:
            return REVISION_NEWER
    except (TypeError, ValueError):
        pass
    return REVISION_UNKNOWN


def _reconciled_path(record: dict):
    metadata = record.get("metadata") or {}
    rows = record.get("records_received")
    if (record.get("status") != "SUCCESS" or metadata.get("storage") != "parquet"
            or not isinstance(rows, int) or rows != record.get("records_inserted")
            or metadata.get("source_rows") != rows or metadata.get("parquet_rows") != rows
            or not isinstance(metadata.get("parquet_path"), str)
            or not isinstance(metadata.get("parquet_bytes"), int)):
        return None
    return published_path(metadata)


def _local_state(record: dict | None) -> tuple[str, int | None, object | None]:
    if record is None:
        return LOCAL_MISSING, None, None
    received = record.get("records_received")
    status = record.get("status")
    if _reconciled_path(record) is not None:
        return LOCAL_ACQUIRED, received, record.get("finished_at")
    metadata = record.get("metadata") or {}
    if status == "SUCCESS" and metadata.get("storage") == "parquet":
        state = LOCAL_INTEGRITY_FAILED if metadata.get("parquet_sha256") else LOCAL_UNVERIFIED
        return state, received if isinstance(received, int) else None, record.get("finished_at")
    if status in {"RUNNING", "DISCOVERING_SOURCE", "DOWNLOADING", "VALIDATING", "IMPORTING", "RECONCILING"}:
        return LOCAL_RUNNING, received if isinstance(received, int) else None, record.get("started_at")
    if status in {"FAILED", "CANCELLED"}:
        return LOCAL_FAILED, received if isinstance(received, int) else None, record.get("finished_at") or record.get("started_at")
    return LOCAL_PARTIAL, received if isinstance(received, int) else None, record.get("finished_at") or record.get("started_at")


def inspect_availability(*, uf: str, year: int, connect_db, catalogue: Callable[[list[int]], dict] | None = None,
                         publications: dict[str, dict] | None = None) -> dict:
    """Merge a fast local check with an optional, explicitly requested catalogue read."""
    if not (isinstance(uf, str) and len(uf) == 2 and uf.isalpha() and uf.isupper()):
        raise ValueError("UF inválida.")
    if not (isinstance(year, int) and 2000 <= year <= 2100):
        raise ValueError("Ano inválido.")
    labels = [f"ano={year}/mes={month:02d}/uf={uf}" for month in range(1, 13)]
    if publications is None:
        publications = published_partitions(connect_db=connect_db, labels=labels)
    with connect_db() as db:
        records = db.execute("""SELECT
            id, status, records_received, records_inserted, started_at, finished_at, metadata
            FROM datasus_ingestion_runs
            WHERE source='opendatasus-csv' AND resource_type='immunization'
              AND metadata->>'storage'='parquet'
              AND metadata->>'partition'=ANY(%s)
            ORDER BY id DESC""", (labels,)).fetchall()
    local = {}
    for item in records:
        label = item["metadata"]["partition"]
        if label not in local:
            local[label] = item
    manifest = catalogue([year]) if catalogue else None
    catalogue_ok = manifest is not None and not manifest.get("errors")
    remote = {(item["year"], item["month"]): item for item in (manifest or {}).get("competences", [])}
    rows = []
    for month, label in enumerate(labels, 1):
        if label in publications:
            local_state, count, changed_at = (LOCAL_ACQUIRED, publications[label]["rows"],
                                              publications[label]["finished_at"])
        else:
            local_state, count, changed_at = _local_state(local.get(label))
        source_state, entry = official_status(remote.get((year, month)), catalogue_ok=catalogue_ok)
        rows.append({
            "Período": f"{month:02d}/{year}",
            "Disponibilidade local": local_state,
            "Fonte oficial": source_state,
            "Registros locais": count,
            "Última atualização": changed_at,
            "Tamanho do recurso": entry.get("content_length"),
            "Atualização da fonte": entry.get("last_modified") or entry.get("listed_last_modified"),
            "Revisão da fonte": source_revision(publications.get(label), entry),
            "Endereço oficial": entry.get("url"),
            "Formato": "ZIP/CSV" if entry else None,
        })
    return {"uf": uf, "year": year, "checked_at": datetime.now(timezone.utc),
            "remote_checked": manifest is not None,
            "remote_checked_at": (manifest or {}).get("checked_at"),
            "remote_error": bool((manifest or {}).get("errors")), "rows": rows}


def official_catalogue(year: int, *, force_refresh: bool = False,
                       discover_catalogue: Callable[..., dict] = discover) -> dict:
    """Read cached official metadata for at most 15 minutes.

    The cache contains only catalogue pages and HEAD headers.  It contains no
    vaccination records and is never used to assert local reconciliation.
    """
    now = time.monotonic()
    cached = _catalogue_cache.get(year)
    if not force_refresh and cached and now - cached[0] < _CATALOGUE_TTL_SECONDS:
        return cached[1]
    manifest = discover_catalogue([year], check_files=True)
    _catalogue_cache[year] = (now, manifest)
    return manifest


def refresh_official_catalogue(year: int) -> dict:
    """Explicit metadata-only refresh; it bypasses the 15-minute cache."""
    return official_catalogue(year, force_refresh=True)
