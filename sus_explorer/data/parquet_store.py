"""Direct ZIP-to-Parquet SI-PNI persistence; PostgreSQL receives metadata only."""
from __future__ import annotations

import logging
import os
import shutil
import uuid
import hashlib
import hmac
import re
import secrets
from functools import lru_cache
from pathlib import Path, PureWindowsPath

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from .csv_source import hash_file
from .persistence.immunization_transform import project
from .persistence.payload_policy import allowed_columns


_HEX64 = re.compile(r"[0-9a-f]{64}")


def root(*, create: bool = True) -> Path:
    value = os.getenv("PARQUET_DATA_DIR")
    if not value:
        raise RuntimeError("PARQUET_DATA_DIR é obrigatório; use uma unidade de dados dedicada")
    path = Path(value).resolve()
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def published_path(metadata: dict) -> Path | None:
    """Resolve a committed file only within its declared partition on the data volume."""
    label = metadata.get("partition", "")
    parts = label.split("/")
    if len(parts) != 3 or not all("=" in part for part in parts):
        return None
    expected = (root(create=False) / parts[0] / parts[1] / parts[2]).resolve()
    value = metadata.get("parquet_path")
    if isinstance(value, str) and PureWindowsPath(value).drive:
        # Ingestion may have run on Windows while the reader runs in Compose.
        # The publication identity is the partition plus the committed basename.
        candidate = expected / PureWindowsPath(value).name
    else:
        candidate = Path(value).resolve() if isinstance(value, str) else expected / "data.parquet"
    candidate = candidate.resolve()
    if candidate.parent != expected or candidate.suffix != ".parquet":
        return None
    if not candidate.is_file():
        return None
    expected_bytes = metadata.get("parquet_bytes")
    if isinstance(expected_bytes, int) and candidate.stat().st_size != expected_bytes:
        return None
    # Fail closed: a publication without its own digest has no proof of integrity.
    # A digest computed now would only describe the file as it is now.
    expected_sha256 = metadata.get("parquet_sha256")
    if not (isinstance(expected_sha256, str) and _HEX64.fullmatch(expected_sha256)):
        return None
    # The ingestion hashed the file and recorded its stat signature at that moment. While
    # the signature is unchanged the file is the one hashed (any replacement or write
    # changes ctime), so a restart need not re-read every partition (SW-17).
    signature = stat_signature(candidate)
    if metadata.get("parquet_signature") == list(signature):
        return candidate
    if _digest(str(candidate), *signature) != expected_sha256:
        logging.getLogger(__name__).error("parquet_integrity_mismatch partition=%s", label)
        return None
    return candidate


def stat_signature(path: Path) -> tuple[int, int, int, int]:
    """Changes whenever the file is replaced or written (ctime cannot be set back)."""
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=4096)
def _digest(path: str, _inode: int, _size: int, _mtime_ns: int, _ctime_ns: int) -> str:
    """SHA-256 of a published file, recomputed only when its stat signature changes."""
    return hash_file(Path(path))


def schema() -> pa.Schema:
    # Strings preserve official codes (leading zeroes included); dates are kept
    # in ISO form and cast only by controlled DuckDB expressions.
    # co_documento is stored once, as record_key (SW-19: the copy was ~37% of the file).
    names = ["record_key", *sorted(allowed_columns() - {"co_documento"})]
    # cell_key: 0..255 per record, a secret keyed hash of its identifier (see cell_key()).
    # Counts are perturbed by a function of the sum of the keys counted (see disclosure).
    return pa.schema([(name, pa.string()) for name in names] + [("cell_key", pa.uint8())])


SECRET_FILE = ".cell_key_secret"
_secrets: dict[Path, bytes] = {}


def cell_key_secret() -> bytes:
    """Perturbation secret of this data volume, created on first use (SW-20).

    It lives next to the Parquets it protects, so copying or backing up the data
    folder keeps it, and nobody has to configure it. Created atomically (written
    to a temporary file, then hard-linked under its final name), so concurrent
    workers all read the same value; never overwritten, never followed through a
    link. Readable only by the importer's user (0600).
    """
    folder = root()
    if folder in _secrets:
        return _secrets[folder]
    path = folder / SECRET_FILE
    if not path.exists():
        temporary = folder / f".{SECRET_FILE}.{os.getpid()}.{uuid.uuid4().hex}"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "w") as stream:
                stream.write(secrets.token_hex(32))
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass  # another worker created it first; use theirs
        finally:
            temporary.unlink(missing_ok=True)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor) as stream:
        value = stream.read().strip()
    if not _HEX64.fullmatch(value):
        raise RuntimeError(f"Chave de ruído inválida em {path.name}; restaure-a do backup da pasta Parquet")
    _secrets[folder] = value.encode()
    return _secrets[folder]


def cell_key(record_key: str) -> int:
    """Perturbation key of one record: HMAC-SHA256(secret, identifier), first byte (SW-20).

    A key drawn at random changed on every reimport, so the same CSV published new
    numbers (and comparing both versions leaked information about small counts). With
    the secret, reimporting reproduces every published value; without it, the keys
    cannot be predicted from the public identifiers.
    """
    return hmac.new(cell_key_secret(), record_key.encode(), hashlib.sha256).digest()[0]


def normalized(row: dict, uf: str) -> dict:
    key, payload, _projection = project(row, uf, csv_source=True)
    values = {name: None for name in SCHEMA.names}
    values["record_key"] = key
    values["cell_key"] = cell_key(key)
    for name, value in payload.items():
        if name in values:
            values[name] = None if value is None else str(value)
    return values


SCHEMA = schema()
# Partitions published before SW-19 also carry co_documento; they remain valid.
LEGACY_COLUMNS = frozenset(SCHEMA.names) | {"co_documento"}


class PartitionWriter:
    def __init__(self, year: int, month: int, uf: str):
        self.year, self.month, self.uf = year, month, uf
        self.work = root() / ".work" / str(uuid.uuid4())
        self.work.mkdir(parents=True, mode=0o700)
        self.raw = self.work / "raw.parquet"
        self.writer = pq.ParquetWriter(self.raw, SCHEMA, compression="zstd")
        self.final = root(create=False) / f"ano={year:04d}" / f"mes={month:02d}" / f"uf={uf}" / f"{uuid.uuid4()}.parquet"
        self.source_rows = 0
        self.duplicates_found = 0

    def write(self, rows: list[dict]) -> None:
        if rows:
            self.writer.write_table(pa.Table.from_pylist(rows, schema=SCHEMA))
            self.source_rows += len(rows)

    def publish(self) -> dict:
        self.writer.close()
        temporary = self.work / "published.parquet"
        connection = duckdb.connect(":memory:")
        try:
            connection.execute("SET memory_limit = ?", [os.getenv("DUCKDB_MEMORY_LIMIT", "4GB")])
            connection.execute("SET threads = ?", [int(os.getenv("DUCKDB_THREADS", "2"))])
            connection.execute("SET temp_directory = ?", [os.getenv("DUCKDB_TEMP_DIRECTORY", str(self.work))])
            # The previous importer rejected duplicate identities. Preserve that
            # invariant; silently dropping a row would change epidemiological data.
            connection.execute("""COPY (
                SELECT * EXCLUDE (rn) FROM (
                  SELECT *, row_number() OVER (PARTITION BY record_key ORDER BY record_key) AS rn
                  FROM read_parquet(?)
                ) WHERE rn = 1
              ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""", [str(self.raw), str(temporary)])
            rows = connection.execute("SELECT count(*) FROM read_parquet(?)", [str(temporary)]).fetchone()[0]
        finally:
            connection.close()
        self.duplicates_found = self.source_rows - rows
        if self.duplicates_found:
            raise ValueError(f"co_documento duplicado no arquivo: {self.duplicates_found} linha(s) repetida(s)")
        self.final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temporary, self.final)
        size = self.final.stat().st_size
        signature = list(stat_signature(self.final))
        digest = hash_file(self.final)
        if list(stat_signature(self.final)) != signature:
            raise RuntimeError("Arquivo Parquet alterado durante a publicação")
        shutil.rmtree(self.work, ignore_errors=True)
        return {"source_rows": self.source_rows, "parquet_rows": int(rows),
                "duplicates_removed": self.source_rows - int(rows),
                "parquet_path": str(self.final), "parquet_bytes": size,
                "parquet_sha256": digest, "parquet_signature": signature}

    def abort(self) -> None:
        try:
            self.writer.close()
        finally:
            shutil.rmtree(self.work, ignore_errors=True)
            self.final.unlink(missing_ok=True)
