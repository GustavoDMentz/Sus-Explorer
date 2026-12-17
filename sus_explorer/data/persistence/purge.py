"""Administrative purge of stored source data (retention, see README.md).

Three scopes, all **dry-run by default** and all written to ``datasus_purge_audit``:

* ``partition``      removes the published Parquet files of ONE ``ano=AAAA/mes=MM/uf=XX``
                     partition, the rejection files of that competence and any legacy
                     raw records, revisions, observations and projection. The ingestion
                     runs are kept (they hold only hashes and counts). The app then
                     reports the partition as unavailable until it is imported again.
                     The source CSV supplied by the operator is not touched.
* ``stale_files``    removes files older than N days that no current publication uses:
                     superseded Parquet versions, abandoned work directories and
                     rejection files.
* ``old_revisions``  removes archived (superseded) payload versions older than N days and
                     keeps the current version of every record.

The tables are append-only for every role. Only the schema owner (the migrator role) can
disable the immutability triggers, and it does so inside one transaction that re-enables
them before committing, so a failure leaves nothing removed and the triggers intact.

    python -m sus_explorer.data.persistence.purge --scope partition \
        --partition ano=2026/mes=01/uf=RS --reason "retirada solicitada pela fonte"
    ... --execute        # without it nothing is removed
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path, PureWindowsPath

from .database import connect_migrator
from .operational_events import event

PARTITION = re.compile(r"ano=[0-9]{4}/mes=(0[1-9]|1[0-2])/uf=[A-Z]{2}")
MIN_REASON = 10
MAX_REASON = 500
LOCK_NAMESPACE = 91627135        # same advisory-lock space as the importers

_RESOURCES = """SELECT DISTINCT source, resource_type, source_resource_id
                FROM datasus_ingestion_runs WHERE metadata->>'partition' = %s"""
_RAW_OF_PARTITION = """SELECT r.id FROM datasus_raw_records r
    JOIN datasus_ingestion_runs run ON r.source = run.source
     AND r.resource_type = run.resource_type AND r.source_resource_id = run.source_resource_id
    WHERE run.metadata->>'partition' = %s"""


class PurgeError(RuntimeError):
    pass


def _validate(scope, reason, partition, older_than_days):
    if not isinstance(reason, str) or not MIN_REASON <= len(reason.strip()) <= MAX_REASON:
        raise PurgeError(f"--reason é obrigatório ({MIN_REASON} a {MAX_REASON} caracteres)")
    if scope == "partition":
        if not isinstance(partition, str) or not PARTITION.fullmatch(partition):
            raise PurgeError("--partition deve ter o formato ano=AAAA/mes=MM/uf=XX")
        if older_than_days is not None:
            raise PurgeError("--older-than-days não se aplica ao escopo partition")
    elif scope in ("old_revisions", "stale_files"):
        if partition is not None:
            raise PurgeError(f"--partition não se aplica ao escopo {scope}")
        if not isinstance(older_than_days, int) or isinstance(older_than_days, bool) or older_than_days < 1:
            raise PurgeError("--older-than-days deve ser um inteiro maior ou igual a 1")
    else:
        raise PurgeError("escopo inválido")


def _data_root() -> Path:
    value = os.getenv("PARQUET_DATA_DIR")
    if not value:
        raise PurgeError("PARQUET_DATA_DIR é obrigatório para remover os arquivos publicados")
    return Path(value).resolve()


def _partition_files(base: Path, partition: str) -> tuple[list[Path], list[Path]]:
    period = f"{partition[4:8]}-{partition[13:15]}"  # ano=AAAA/mes=MM/uf=XX
    published = sorted((base / partition).glob("*.parquet"))
    rejected = sorted((base / ".rejected").glob(f"*{period}-*"))
    return published, rejected


def _stale_files(connection, base: Path, days: int) -> dict[str, list[Path]]:
    running = _count(connection, "SELECT count(*) AS n FROM datasus_ingestion_runs WHERE status = 'RUNNING'")
    if running:
        raise PurgeError("Há uma ingestão em andamento; aguarde ou feche a execução órfã")
    rows = connection.execute("""SELECT DISTINCT ON (metadata->>'partition')
            metadata->>'partition' AS partition, metadata->>'parquet_path' AS path
        FROM datasus_ingestion_runs
        WHERE status = 'SUCCESS' AND metadata->>'storage' = 'parquet'
        ORDER BY metadata->>'partition', id DESC""").fetchall()
    current = {(row["partition"], PureWindowsPath(row["path"]).name) for row in rows if row["path"]}
    cutoff = time.time() - days * 86400
    old = lambda paths: sorted(path for path in paths if path.lstat().st_mtime < cutoff)
    parquet = [path for path in base.glob("ano=*/mes=*/uf=*/*.parquet")
               if (path.parent.relative_to(base).as_posix(), path.name) not in current]
    if parquet and not current:
        # Most likely the directory and the database do not belong together.
        raise PurgeError("Nenhuma publicação registrada no banco; recuso apagar arquivos Parquet")
    return {"parquet_files": old(parquet), "rejected_files": old(base.glob(".rejected/*")),
            "work_entries": old(base.glob(".work/*"))}


def _remove(files: dict[str, list[Path]]) -> None:
    for paths in files.values():
        for path in paths:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)


def _count(connection, query, values=()):
    return connection.execute(query, values).fetchone()["n"]


def _legacy_tables(connection) -> bool:
    """Phase-2 tables (ADR-0001) exist only where migration 020 kept them because they held rows."""
    return connection.execute("SELECT to_regclass('datasus_raw_records') IS NOT NULL AS present"
                              ).fetchone()["present"]


def _partition_counts(connection, partition):
    if not _legacy_tables(connection):
        return {}
    return {
        "raw_records": _count(connection, f"SELECT count(*) AS n FROM ({_RAW_OF_PARTITION}) x", (partition,)),
        "revisions": _count(connection, f"""SELECT count(*) AS n FROM datasus_raw_record_revisions
            WHERE raw_record_id IN ({_RAW_OF_PARTITION})""", (partition,)),
        "observations": _count(connection, f"""SELECT count(*) AS n FROM datasus_raw_record_observations
            WHERE raw_record_id IN ({_RAW_OF_PARTITION})""", (partition,)),
        "immunization_records": _count(connection, f"""SELECT count(*) AS n FROM immunization_records
            WHERE source_record_id IN ({_RAW_OF_PARTITION})""", (partition,)),
    }


def _revision_counts(connection, days):
    if not _legacy_tables(connection):
        return {"revisions": 0}
    return {"revisions": _count(connection, """SELECT count(*) AS n FROM datasus_raw_record_revisions
            WHERE superseded_at < clock_timestamp() - make_interval(days => %s)""", (days,))}


def purge(connection, *, scope: str, reason: str, partition: str | None = None,
          older_than_days: int | None = None, execute: bool = False) -> dict:
    """Plan (default) or perform a purge. Returns the counts that were or would be removed."""
    _validate(scope, reason, partition, older_than_days)
    reason = reason.strip()
    base = None if scope == "old_revisions" else _data_root()
    files: dict[str, list[Path]] = {}
    locks = []
    try:
        if scope == "partition":
            running = _count(connection, """SELECT count(*) AS n FROM datasus_ingestion_runs
                WHERE metadata->>'partition' = %s AND status = 'RUNNING'""", (partition,))
            if running:
                raise PurgeError("Há uma ingestão em andamento nesta partição; aguarde ou feche a execução órfã")
            for row in connection.execute(_RESOURCES, (partition,)).fetchall():
                got = connection.execute("SELECT pg_try_advisory_lock(%s, hashtext(%s)) AS ok",
                                         (LOCK_NAMESPACE, row["source_resource_id"])).fetchone()["ok"]
                if not got:
                    raise PurgeError("Outra ingestão ocupa esta partição")
                locks.append(row["source_resource_id"])
            connection.commit()
            counts = _partition_counts(connection, partition)
            published, rejected = _partition_files(base, partition)
            files = {"parquet_files": published, "rejected_files": rejected}
        elif scope == "stale_files":
            counts = {}
            files = _stale_files(connection, base, older_than_days)
        else:
            counts = _revision_counts(connection, older_than_days)
        counts.update({name: len(paths) for name, paths in files.items()})
        if scope == "partition" and not any(counts.values()):
            # Success with nothing removed would read as "the data is gone".
            raise PurgeError("Nada encontrado para a partição; confira --partition e PARQUET_DATA_DIR")
        counts = {"dry_run": not execute, **counts}
        if not execute:
            _audit(connection, scope, partition, older_than_days, True, reason, counts)
            connection.commit()
            event("purge_planned", scope=scope, partition=partition, counts=counts)
            return counts
        try:
            with connection.transaction():
                connection.execute("SET LOCAL lock_timeout = '10s'")
                legacy = _legacy_tables(connection)
                if legacy:
                    connection.execute("ALTER TABLE datasus_raw_record_revisions DISABLE TRIGGER raw_revisions_immutable")
                    connection.execute("ALTER TABLE datasus_raw_record_observations DISABLE TRIGGER raw_observations_immutable")
                if scope == "partition" and legacy:
                    ids = f"SELECT id FROM ({_RAW_OF_PARTITION}) x"
                    connection.execute(f"DELETE FROM datasus_raw_record_observations WHERE raw_record_id IN ({ids})", (partition,))
                    connection.execute(f"DELETE FROM datasus_raw_record_revisions WHERE raw_record_id IN ({ids})", (partition,))
                    connection.execute(f"DELETE FROM immunization_records WHERE source_record_id IN ({ids})", (partition,))
                    connection.execute(f"DELETE FROM datasus_raw_records WHERE id IN ({ids})", (partition,))
                elif scope == "old_revisions" and legacy:
                    connection.execute("""DELETE FROM datasus_raw_record_revisions
                        WHERE superseded_at < clock_timestamp() - make_interval(days => %s)""", (older_than_days,))
                if legacy:
                    connection.execute("ALTER TABLE datasus_raw_record_revisions ENABLE TRIGGER raw_revisions_immutable")
                    connection.execute("ALTER TABLE datasus_raw_record_observations ENABLE TRIGGER raw_observations_immutable")
                _audit(connection, scope, partition, older_than_days, False, reason, counts)
        except Exception as exc:
            connection.rollback()
            event("purge_failed", level="ERROR", scope=scope, error_type=type(exc).__name__)
            raise PurgeError("Falha no expurgo; nada foi removido (requer o papel proprietário do schema)") from exc
        try:
            _remove(files)
        except OSError as exc:
            event("purge_failed", level="ERROR", scope=scope, error_type=type(exc).__name__)
            raise PurgeError("Registros removidos, mas há arquivos que não puderam ser apagados; "
                             "corrija a permissão e execute de novo") from exc
        event("purge_executed", scope=scope, partition=partition, counts=counts)
        return counts
    finally:
        for resource in locks:
            try:
                connection.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (LOCK_NAMESPACE, resource))
                connection.commit()
            except Exception:
                connection.rollback()


def _audit(connection, scope, partition, older_than_days, dry_run, reason, counts):
    connection.execute(
        """INSERT INTO datasus_purge_audit (scope, partition, older_than_days, dry_run, reason, counts)
           VALUES (%s, %s, %s, %s, %s, %s::jsonb)""",
        (scope, partition, older_than_days, dry_run, reason, json.dumps(counts)),
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Expurgo administrativo (simulação por padrão)")
    parser.add_argument("--scope", choices=("partition", "old_revisions", "stale_files"), required=True)
    parser.add_argument("--partition", help="ano=AAAA/mes=MM/uf=XX (escopo partition)")
    parser.add_argument("--older-than-days", type=int,
                        help="idade mínima (escopos old_revisions e stale_files)")
    parser.add_argument("--reason", required=True, help="motivo, registrado na auditoria")
    parser.add_argument("--execute", action="store_true", help="remove de fato; sem isto é só simulação")
    args = parser.parse_args(argv)
    try:
        with connect_migrator() as connection:
            result = purge(connection, scope=args.scope, reason=args.reason, partition=args.partition,
                           older_than_days=args.older_than_days, execute=args.execute)
    except PurgeError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["dry_run"]:
        print("Simulação: nada foi removido. Reexecute com --execute para remover.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
