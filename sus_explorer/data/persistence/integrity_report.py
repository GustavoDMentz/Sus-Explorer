"""List the published partitions whose integrity cannot be proven.

    python -m sus_explorer.data.persistence.integrity_report

A partition published before digests existed is never "upgraded" by hashing the file
now: that would only describe the file as it is today. The way out is to import the
competence again from its source CSV (ingest-csv --force), which records a new digest.
"""
from __future__ import annotations

import json
import sys

from ..parquet_store import published_path
from .database import connect_reader

_LATEST = """SELECT DISTINCT ON (metadata->>'partition') id, metadata
    FROM datasus_ingestion_runs
    WHERE source='opendatasus-csv' AND resource_type='immunization'
      AND status='SUCCESS' AND metadata->>'storage'='parquet'
    ORDER BY metadata->>'partition', id DESC"""


def report(connect_db=connect_reader) -> list[dict]:
    with connect_db() as db:
        rows = db.execute(_LATEST).fetchall()
    problems = []
    for row in rows:
        metadata = row["metadata"] or {}
        if not metadata.get("parquet_sha256"):
            state = "sem_hash"
        elif published_path(metadata) is None:
            state = "divergente_ou_ausente"
        else:
            continue
        problems.append({"partition": metadata.get("partition"), "ingestion_run_id": row["id"],
                         "state": state, "action": "reimportar com ingest-csv --force"})
    return problems


def main() -> int:
    problems = report()
    print(json.dumps(problems, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
