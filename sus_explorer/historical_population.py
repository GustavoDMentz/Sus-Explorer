"""Catalogue-driven, resumable national SI-PNI historical population.

This is deliberately a planner/queue feeder: the persistent acquisition worker
remains the only process allowed to download and process a ZIP.  It discovers
the official catalogue on every refill, so no historical year interval is
embedded in code.
"""
from __future__ import annotations

from .data.persistence.ingest_csv import UFS
from .data.parquet_store import published_path
from .data.remote.opendatasus_catalog import discover_all

BENCHMARK_PARTITIONS = frozenset(
    f"ano=2026/mes=05/uf={uf}" for uf in UFS
)


def partitions_for(entry: dict) -> list[str]:
    return [f"ano={entry['year']}/mes={entry['month']:02d}/uf={uf}" for uf in sorted(UFS)]


def reconciled_partitions(connection) -> set[str]:
    """Return only partitions whose latest exact source snapshot succeeded."""
    rows = connection.execute("""SELECT DISTINCT ON (metadata->>'partition') metadata, status, records_received, records_inserted
        FROM datasus_ingestion_runs
        WHERE resource_type='immunization' AND status='SUCCESS'
          AND metadata->>'storage'='parquet' AND metadata ? 'partition'
        ORDER BY metadata->>'partition', id DESC""").fetchall()
    return {row['metadata']['partition'] for row in rows
            if row['status'] == 'SUCCESS'
            and row['metadata'].get('source_rows') == row['records_received']
            and row['metadata'].get('parquet_rows') == row['records_inserted']
            and published_path(row['metadata']) is not None}


def next_resource(connection, *, catalogue=discover_all) -> tuple[dict | None, dict]:
    """Find the next complete national monthly resource, newest benchmark first.

    An incomplete resource is not skipped: it is returned with just the UFs
    still missing, which makes recovery idempotent and avoids re-acquisition of
    completed state slices.
    """
    manifest = catalogue(check_files=True)
    if manifest.get('errors'):
        raise RuntimeError('Catálogo oficial incompleto; população histórica não avança')
    complete = reconciled_partitions(connection)
    available = [entry for entry in manifest['competences']
                 if entry.get('state') == 'available' and isinstance(entry.get('content_length'), int)]
    for entry in sorted(available, key=lambda item: (item['year'], item['month'])):
        needed = [label for label in partitions_for(entry) if label not in complete]
        if needed:
            return dict(entry, partitions=needed), manifest
    return None, manifest


def summary(connection, *, catalogue=discover_all) -> dict:
    """Measured historical coverage; unavailable resources never count as zero."""
    candidate, manifest = next_resource(connection, catalogue=catalogue)
    complete = reconciled_partitions(connection)
    available = [entry for entry in manifest['competences'] if entry.get('state') == 'available']
    expected = {label for entry in available for label in partitions_for(entry)}
    return {
        'resources_discovered': len(manifest['competences']),
        'resources_eligible': len(available),
        'resources_pending': sum(1 for entry in available if any(label not in complete for label in partitions_for(entry))),
        'partitions_reconciled': len(complete & expected),
        'partitions_pending': len(expected - complete),
        'years_available': sorted({entry['year'] for entry in available}),
        'next_resource': None if candidate is None else f"{candidate['year']}-{candidate['month']:02d}",
        'catalog_checked_at': manifest['checked_at'],
    }


def benchmark_reconciled(connection) -> bool:
    """May/2026 is a gate only; it is never mistaken for historical completion."""
    return BENCHMARK_PARTITIONS <= reconciled_partitions(connection)


def enqueue_next(jobs, *, catalogue=discover_all) -> dict | None:
    """Queue exactly one remaining official resource after the benchmark gate."""
    if not benchmark_reconciled(jobs.connection):
        return None
    entry, _manifest = next_resource(jobs.connection, catalogue=catalogue)
    return jobs.create_or_get(entry['partitions']) if entry else None
