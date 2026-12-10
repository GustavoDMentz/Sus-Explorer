"""Separate local Parquet publication from official catalogue metadata."""
from __future__ import annotations

from datetime import datetime, timezone
import time
from typing import Callable

from .data.remote.opendatasus_catalog import discover
from .data.parquet_store import published_path

_CATALOGUE_TTL_SECONDS = 900
_catalogue_cache: dict[int, tuple[float, dict]] = {}


LOCAL_ACQUIRED = "Dados disponíveis e reconciliados"
LOCAL_PARTIAL = "Dados processados parcialmente"
LOCAL_RUNNING = "Ingestão em andamento"
LOCAL_FAILED = "Falha de processamento"
LOCAL_MISSING = "Dados não processados"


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


def _local_state(record: dict | None) -> tuple[str, int | None, object | None]:
    if record is None:
        return LOCAL_MISSING, None, None
    metadata = record.get("metadata") or {}
    received = record.get("records_received")
    source_rows = metadata.get("source_rows")
    status = record.get("status")
    if (status == "SUCCESS" and metadata.get("storage") == "parquet"
            and isinstance(source_rows, int) and source_rows == received
            and metadata.get("parquet_rows") == record.get("records_inserted")
            and published_path(metadata) is not None):
        return LOCAL_ACQUIRED, received, record.get("finished_at")
    if status in {"RUNNING", "DISCOVERING_SOURCE", "DOWNLOADING", "VALIDATING", "IMPORTING", "RECONCILING"}:
        return LOCAL_RUNNING, received if isinstance(received, int) else None, record.get("updated_at")
    if status in {"FAILED", "CANCELLED"}:
        return LOCAL_FAILED, received if isinstance(received, int) else None, record.get("finished_at") or record.get("updated_at")
    return LOCAL_PARTIAL, received if isinstance(received, int) else None, record.get("updated_at") or record.get("finished_at")


def inspect_availability(*, uf: str, year: int, connect_db, catalogue: Callable[[list[int]], dict] | None = None) -> dict:
    """Merge a fast local check with an optional, explicitly requested catalogue read."""
    if not (isinstance(uf, str) and len(uf) == 2 and uf.isalpha() and uf.isupper()):
        raise ValueError("UF inválida.")
    if not (isinstance(year, int) and 2000 <= year <= 2100):
        raise ValueError("Ano inválido.")
    labels = [f"ano={year}/mes={month:02d}/uf={uf}" for month in range(1, 13)]
    with connect_db() as db:
        records = db.execute("""SELECT
            id, status, records_received, records_inserted, finished_at, updated_at, metadata
            FROM datasus_ingestion_runs
            WHERE resource_type='immunization' AND metadata->>'storage'='parquet'
              AND metadata->>'partition'=ANY(%s)
            ORDER BY id DESC""", (labels,)).fetchall()
    local = {}
    for item in records:
        label = item["metadata"]["partition"]
        if label not in local or (_local_state(local[label])[0] != LOCAL_ACQUIRED
                                  and _local_state(item)[0] == LOCAL_ACQUIRED):
            local[label] = item
    manifest = catalogue([year]) if catalogue else None
    catalogue_ok = manifest is not None and not manifest.get("errors")
    remote = {(item["year"], item["month"]): item for item in (manifest or {}).get("competences", [])}
    rows = []
    for month, label in enumerate(labels, 1):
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
