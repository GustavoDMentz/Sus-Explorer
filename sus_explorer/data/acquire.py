"""Download and prepare one official monthly file for import (SW-01).

Runs with internet access and **no database access**: it only writes under
RAW_DATA_DIR. The import itself stays in ``local_csv`` (database, no internet),
which checks the CSV against this ZIP again before publishing anything.

Steps, each safe to repeat:
1. find the competence in the official catalogue (URL, size, ETag);
2. download the ZIP, resuming a partial ``.part`` file with an HTTP Range request;
3. refuse it unless size and ETag match the catalogue;
4. extract its single CSV, streamed and bounded by the size the ZIP declares.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import zipfile
from pathlib import Path

import requests

from .persistence.local_csv import catalog_entry
from .source_verification import etag_matches

# Only the official OpenDataSUS bucket. Redirects are not followed.
ALLOWED_PREFIXES = ("https://s3.sa-east-1.amazonaws.com/ckan.saude.gov.br/PNI/",)
CHUNK = 1024 * 1024
SPACE_MARGIN = 1024 ** 3  # keep 1 GiB free after each step


class AcquisitionError(RuntimeError):
    """A step failed; the message says what to do."""


def raw_paths(raw_root: Path, year: int, month: int) -> tuple[Path, Path]:
    folder = raw_root / "vaccination" / f"{year:04d}" / f"{month:02d}"
    stem = f"{year:04d}-{month:02d}"
    return folder / f"{stem}.zip", folder / f"{stem}.csv"


def require_space(folder: Path, needed: int, what: str) -> None:
    free = shutil.disk_usage(folder).free
    if free < needed + SPACE_MARGIN:
        raise AcquisitionError(
            f"Espaço insuficiente para {what}: são necessários {(needed + SPACE_MARGIN) / 1024**3:.1f} GiB "
            f"livres em {folder}, há {free / 1024**3:.1f} GiB.")


def download(url: str, destination: Path, expected_size: int, *, session=None,
             allowed_prefixes=ALLOWED_PREFIXES, timeout=(15, 120)) -> Path:
    """Download ``url`` to ``destination``, resuming ``destination.part``; exact size required."""
    if not any(url.startswith(prefix) for prefix in allowed_prefixes):
        raise AcquisitionError("URL fora da origem oficial permitida")
    if destination.exists() and destination.stat().st_size == expected_size:
        return destination
    session = session or requests.Session()
    partial = destination.with_name(destination.name + ".part")
    offset = partial.stat().st_size if partial.exists() else 0
    if offset > expected_size:
        partial.unlink()
        offset = 0
    require_space(destination.parent, expected_size - offset, "o download")
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    try:
        written = _receive(session, url, headers, timeout, partial, offset, expected_size)
    except requests.RequestException as exc:
        # What arrived stays in the .part file; the next run resumes from it.
        raise AcquisitionError(f"Conexão interrompida ({type(exc).__name__}); rode de novo para retomar") from None
    if written != expected_size:
        raise AcquisitionError(
            f"Download incompleto ({written} de {expected_size} bytes); rode de novo para retomar")
    os.replace(partial, destination)
    return destination


def _receive(session, url, headers, timeout, partial: Path, offset: int, expected_size: int) -> int:
    with session.get(url, headers=headers, stream=True, timeout=timeout, allow_redirects=False) as response:
        if offset and response.status_code == 206:
            if not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                raise AcquisitionError("O servidor retomou o download de um ponto diferente")
            mode = "ab"
        elif response.status_code == 200:
            offset, mode = 0, "wb"  # no resume support: start over
        else:
            raise AcquisitionError(f"Download recusado pela origem (HTTP {response.status_code})")
        written = offset
        with partial.open(mode) as target:
            for block in response.iter_content(CHUNK):
                written += len(block)
                if written > expected_size:
                    raise AcquisitionError("A origem enviou mais bytes que o tamanho do catálogo")
                target.write(block)
    return written


def extract_csv(zip_path: Path, csv_path: Path) -> Path:
    """Extract the ZIP's only CSV, never writing more than the size it declares."""
    with zipfile.ZipFile(zip_path) as archive:
        members = [item for item in archive.infolist() if not item.is_dir()]
        if len(members) != 1 or not members[0].filename.lower().endswith(".csv"):
            raise AcquisitionError("O ZIP oficial deve conter exatamente um CSV")
        member = members[0]
        if csv_path.exists() and csv_path.stat().st_size == member.file_size:
            return csv_path
        require_space(csv_path.parent, member.file_size, "extrair o CSV")
        partial = csv_path.with_name(csv_path.name + ".part")
        written = 0
        with archive.open(member) as source, partial.open("wb") as target:
            while block := source.read(CHUNK):
                written += len(block)
                if written > member.file_size:
                    partial.unlink()
                    raise AcquisitionError("O CSV excede o tamanho declarado no ZIP")
                target.write(block)
    os.replace(partial, csv_path)
    return csv_path


def acquire(catalog: Path, year: int, month: int, *, raw_root: Path, session=None,
            allowed_prefixes=ALLOWED_PREFIXES) -> dict:
    entry = catalog_entry(catalog, year, month)
    url, size, etag = entry.get("url"), entry.get("content_length"), entry.get("etag")
    if entry.get("state") not in (None, "available") or not url or not isinstance(size, int) or not etag:
        raise AcquisitionError("A competência não está disponível no catálogo; atualize o catálogo")
    zip_path, csv_path = raw_paths(raw_root, year, month)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    download(url, zip_path, size, session=session, allowed_prefixes=allowed_prefixes)
    if not etag_matches(zip_path, etag):
        rejected = zip_path.with_name(zip_path.name + ".rejeitado")
        os.replace(zip_path, rejected)
        raise AcquisitionError(f"ETag do ZIP difere do catálogo; arquivo separado em {rejected.name}")
    extract_csv(zip_path, csv_path)
    return {"year": year, "month": month, "zip": str(zip_path), "csv": str(csv_path),
            "content_length": size, "etag": etag, "resource_id": entry["resource_id"]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--month", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        result = acquire(args.catalog, args.year, args.month,
                         raw_root=Path(os.environ.get("RAW_DATA_DIR", "data/raw")))
    except (AcquisitionError, ValueError) as exc:
        print(f"ERRO: {exc}")
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
