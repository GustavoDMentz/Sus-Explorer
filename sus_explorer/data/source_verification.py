"""Check a local source file against the official catalogue metadata.

OpenDataSUS publishes no checksum of its own. What the catalogue records for each
monthly ZIP is the size and the S3 ETag observed over HTTPS. A ZIP that matches both,
and whose CSV member is byte-identical to the CSV being imported, is reported as
"conferido com metadados oficiais". MD5 (the basis of the ETag) resists accidental
substitution, not a deliberate collision: this is a consistency check, not a signature.
"""
from __future__ import annotations

import hashlib
import math
import re
import zipfile
from pathlib import Path

DECLARED = "operator_declared"
OPERATOR_SHA256 = "operator_sha256"
OFFICIAL_METADATA = "official_metadata"

_ETAG = re.compile(r'^"?([0-9a-f]{32})(?:-(\d{1,5}))?"?$')
_MIB = 1024 * 1024
# Part sizes used by common S3 uploaders; the part count in the ETag narrows them down.
# MD5 only reproduces the S3 ETag; it protects nothing (usedforsecurity=False).
_PART_SIZES = (5, 8, 15, 16, 32, 50, 64, 100, 128, 256, 512)


def etag_matches(path: Path, etag: str) -> bool:
    match = _ETAG.fullmatch((etag or "").strip().lower())
    if not match:
        raise ValueError("ETag do catálogo em formato desconhecido")
    expected, parts = match.group(1), match.group(2)
    size = path.stat().st_size
    if parts is None:
        return _md5(path, None) == [expected]
    count = int(parts)
    for mib in _PART_SIZES:
        part = mib * _MIB
        if math.ceil(size / part) != count:
            continue
        digests = _md5(path, part)
        if hashlib.md5(b"".join(bytes.fromhex(d) for d in digests), usedforsecurity=False).hexdigest() == expected:
            return True
    return False


def _md5(path: Path, part: int | None) -> list[str]:
    digests, current, filled = [], hashlib.md5(usedforsecurity=False), 0
    with path.open("rb") as stream:
        while block := stream.read(_MIB):
            current.update(block)
            filled += len(block)
            if part and filled >= part:
                digests.append(current.hexdigest())
                current, filled = hashlib.md5(usedforsecurity=False), 0
    if filled or not digests:
        digests.append(current.hexdigest())
    return digests


def verify_official_zip(zip_path: Path, entry: dict, csv_sha256: str) -> dict:
    """Raise ValueError unless the ZIP matches the catalogue and contains exactly this CSV."""
    zip_path = zip_path.resolve(strict=True)
    expected_size = entry.get("content_length")
    if not isinstance(expected_size, int) or zip_path.stat().st_size != expected_size:
        raise ValueError("Tamanho do ZIP difere do registrado no catálogo oficial")
    if not etag_matches(zip_path, entry.get("etag") or ""):
        raise ValueError("ETag do ZIP difere do registrado no catálogo oficial")
    with zipfile.ZipFile(zip_path) as archive:
        members = [item for item in archive.infolist() if not item.is_dir()]
        if len(members) != 1 or not members[0].filename.lower().endswith(".csv"):
            raise ValueError("O ZIP oficial deve conter exatamente um CSV")
        digest = hashlib.sha256()
        with archive.open(members[0]) as stream:  # streamed: never held in memory
            while block := stream.read(_MIB):
                digest.update(block)
    if digest.hexdigest() != csv_sha256:
        raise ValueError("O CSV informado não é o conteúdo do ZIP oficial")
    return {"method": "catalog_size_etag_and_zip_member_sha256",
            "resource_id": entry.get("resource_id"), "url": entry.get("url"),
            "content_length": expected_size, "etag": entry.get("etag"),
            "last_modified": entry.get("last_modified"),
            "zip_member": members[0].filename,
            "limitation": "ETag S3 baseado em MD5; não é assinatura da fonte"}
