"""Explicit, read-only acquisition planning for missing SI-PNI partitions."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from .availability import official_catalogue
from .data.remote.opendatasus_catalog import discover
from .query_result import months


def staging_status() -> dict:
    """Read-only capacity report for the configured staging filesystem."""
    path = Path(os.getenv("ACQUISITION_STAGING_DIR", "/staging")).resolve()
    usage = shutil.disk_usage(path)
    return {"path": str(path), "total_bytes": usage.total, "used_bytes": usage.used,
            "free_bytes": usage.free}


def required_partitions(plan) -> list[tuple[int, int, str]]:
    """Return only the official monthly/UF slices needed by a validated plan."""
    if not plan.uf:
        return []
    if plan.operation in {"timeseries", "temporal"}:
        return [(year, month, plan.uf) for year, month in months(
            plan.start_year, plan.start_month, plan.end_year, plan.end_month)]
    if plan.year is None:
        return []
    selected_months = [plan.month] if plan.month else list(range(1, 13))
    return [(plan.year, month, plan.uf) for month in selected_months]


def acquisition_details(plan, *, reason: str, partitions: list[str] | None = None) -> dict:
    requested = partitions if partitions is not None else [
        f"ano={year}/mes={month:02d}/uf={uf}" for year, month, uf in required_partitions(plan)]
    parsed = []
    for label in requested:
        match = re.fullmatch(r"ano=(\d{4})/mes=(\d{2})/uf=([A-Z]{2})", label)
        if match is None:
            raise ValueError("Partição de aquisição inválida")
        parsed.append((int(match.group(1)), int(match.group(2)), match.group(3)))
    partitions = parsed
    if not partitions:
        return {"reason": reason, "partitions": [], "commands": []}
    years = sorted({year for year, _, _ in partitions})
    commands = [
        "python -m sus_explorer.data.remote.opendatasus_catalog --years "
        + " ".join(str(year) for year in years)
        + " --manifest audit/opendatasus-pni.json --write"
    ]
    commands.extend(
        "python -m sus_explorer.data.remote.incremental_import "
        f"--catalog audit/opendatasus-pni.json --year {year} --month {month} "
        "--staging <DIRETORIO-DE-STAGING> --ufs " + uf
        for year, month, uf in partitions
    )
    return {
        "reason": reason,
        "partitions": [f"ano={year}/mes={month:02d}/uf={uf}" for year, month, uf in partitions],
        "commands": commands,
        "estimate_status": "Pendente de consulta somente leitura ao catálogo oficial.",
    }


def estimate_acquisition(partitions: list[str]) -> dict:
    """Read catalog pages and HEAD metadata; never download or write a ZIP."""
    parsed = []
    for label in partitions:
        match = re.fullmatch(r"ano=(\d{4})/mes=(\d{2})/uf=[A-Z]{2}", label)
        if match is None:
            raise ValueError("Partição de aquisição inválida")
        year, month = int(match.group(1)), int(match.group(2))
        parsed.append((year, month, label))
    years = sorted({year for year, _, _ in parsed})
    manifests = [official_catalogue(year, discover_catalogue=discover) for year in years]
    errors = {}
    for item in manifests:
        reported = item.get("errors", {})
        if isinstance(reported, dict):
            errors.update(reported)
        elif reported:  # compatibility with early callers that returned a list
            errors.update({str(index): str(value) for index, value in enumerate(reported)})
    manifest = {
        "errors": errors,
        "competences": [row for item in manifests for row in item["competences"]],
    }
    entries = {(row["year"], row["month"]): row for row in manifest["competences"]}
    rows = []
    for year, month, label in parsed:
        entry = entries.get((year, month))
        rows.append({
            "partition": label,
            "available": bool(entry and entry.get("state") == "available"),
            "compressed_bytes": entry.get("content_length") if entry else None,
            "url": entry.get("url") if entry else None,
        })
    # The source ZIP is national: selecting several UFs for one competence
    # downloads it once. Disk estimates must therefore deduplicate months.
    unique_resources = {(year, month): entries.get((year, month)) for year, month, _ in parsed}
    sizes = [entry["content_length"] for entry in unique_resources.values()
             if entry and isinstance(entry.get("content_length"), int)]
    try:
        margin_gib = int(os.getenv("ACQUISITION_MIN_FREE_GIB", "8"))
    except ValueError:
        margin_gib = 8
    max_zip = max(sizes, default=0)
    retain_sources = os.getenv("ACQUISITION_DELETE_STAGING_AFTER_SUCCESS", "1") != "1"
    # The downloader writes a single ``.part`` and atomically renames it to
    # the final ZIP.  It never needs a complete partial *and* final copy of
    # the same resource.  CSV members are read from the archive, not extracted.
    source_storage = sum(sizes) if retain_sources else max_zip
    minimum_staging = source_storage
    minimum_staging += max(1, margin_gib) * 1024 ** 3
    return {"rows": rows, "catalog_errors": manifest["errors"], "known_compressed_bytes": sum(sizes),
            "max_single_compressed_bytes": max_zip,
            "source_storage_bytes": source_storage,
            "minimum_staging_bytes": minimum_staging,
            "retains_staging_sources": retain_sources,
            "partitions": sorted({label for _, _, label in parsed})}


class AcquisitionRequired(RuntimeError):
    def __init__(self, plan, reason: str, *, partitions: list[str] | None = None):
        self.details = acquisition_details(plan, reason=reason, partitions=partitions)
        super().__init__(reason)
