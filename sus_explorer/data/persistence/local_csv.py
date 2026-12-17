"""Import a locally supplied official monthly CSV."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from ..csv_source import UFS, hash_file
from ..source_verification import OFFICIAL_METADATA, OPERATOR_SHA256, verify_official_zip
from .ingest_parquet import ingest_parquet_many


def catalog_entry(catalog: Path, year: int, month: int) -> dict:
    document = json.loads(catalog.read_text(encoding="utf-8"))
    matches = [entry for entry in document.get("competences", [])
               if entry.get("year") == year and entry.get("month") == month]
    if len(matches) != 1:
        raise ValueError("Competência ausente ou duplicada no catálogo")
    resource_id = matches[0].get("resource_id")
    if not isinstance(resource_id, str) or not resource_id or len(resource_id) > 300:
        raise ValueError("Competência sem identificador de recurso no catálogo")
    return matches[0]


def import_local_csv(*, catalog: Path, year: int, month: int, ufs: list[str],
                     csv_path: Path | None = None, force: bool = False,
                     expected_sha256: str | None = None, source_zip: Path | None = None,
                     importer=ingest_parquet_many) -> dict[str, dict]:
    if not 2020 <= year <= 2100 or not 1 <= month <= 12:
        raise ValueError("Competência inválida")
    if [uf.casefold() for uf in ufs] in (["todas"], ["all"]):
        ufs = sorted(UFS)
    selected = sorted(set(ufs))
    if not selected or len(selected) != len(ufs) or any(uf not in UFS for uf in selected):
        raise ValueError("Lista de UFs inválida")
    entry = catalog_entry(catalog, year, month)
    raw_root = Path(os.environ.get("RAW_DATA_DIR", "data/raw"))
    source = csv_path or raw_root / "vaccination" / f"{year:04d}" / f"{month:02d}" / f"{year:04d}-{month:02d}.csv"
    source = source.resolve(strict=True)
    if not source.is_file() or source.suffix.lower() != ".csv" or source.stat().st_size == 0:
        raise ValueError("Fonte local deve ser um CSV regular e não vazio")
    # The catalogue identifies the resource, not the file. Without a check the origin
    # stays "declared by the operator", and the interface says so.
    verification = {}
    if expected_sha256 is not None or source_zip is not None:
        digest = hash_file(source)
        verification["source_sha256"] = digest
        if expected_sha256 is not None:
            if digest != expected_sha256.strip().lower():
                raise ValueError("SHA-256 do CSV difere do informado em --expected-sha256")
            verification.update(source_origin=OPERATOR_SHA256,
                                source_verification={"method": "operator_supplied_sha256"})
        if source_zip is not None:
            verification.update(source_origin=OFFICIAL_METADATA,
                                source_verification=verify_official_zip(source_zip, entry, digest))
    return importer(source, year=year, month=month, ufs=selected,
                    resource_id=entry["resource_id"], force=force, require_nonempty=True,
                    **verification)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True,
                        help="Catálogo oficial que contém a competência solicitada")
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--month", type=int, required=True)
    parser.add_argument("--ufs", nargs="+", required=True,
                        help='Siglas das UFs, ou "todas" para as 27')
    parser.add_argument("--file", type=Path, help="CSV local; padrão: RAW_DATA_DIR/vaccination/AAAA/MM/AAAA-MM.csv")
    parser.add_argument("--force", action="store_true", help="Reprocessar mesmo SHA-256 após revisão explícita")
    parser.add_argument("--source-zip", type=Path,
                        help="ZIP oficial baixado do catálogo; confere tamanho, ETag e conteúdo do CSV")
    parser.add_argument("--expected-sha256",
                        help="SHA-256 do CSV obtido por canal próprio; a importação falha se divergir")
    args = parser.parse_args(argv)
    results = import_local_csv(catalog=args.catalog, year=args.year, month=args.month,
                               ufs=args.ufs, csv_path=args.file, force=args.force,
                               expected_sha256=args.expected_sha256, source_zip=args.source_zip)
    print(json.dumps({uf: {"ingestion_run_id": row["id"], "status": row["status"],
                           "records_received": row["records_received"]}
                      for uf, row in results.items()}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
