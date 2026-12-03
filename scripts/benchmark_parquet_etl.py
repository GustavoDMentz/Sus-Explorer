"""Profile the removed CSV validation pass against one-pass ZIP/CSV conversion.

Run on a reproducible, unchanged excerpt of an official resource. This isolates
the CSV/Parquet path; it does not claim to benchmark the legacy PostgreSQL writes.
"""
from __future__ import annotations

import argparse
import cProfile
import json
import os
import pstats
import time
import threading
from collections import Counter
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import duckdb
try:
    import psutil
except ImportError:
    psutil = None

from sus_explorer.data.parquet_store import PartitionWriter, normalized
from sus_explorer.data.persistence.ingest_csv import UFS, _hash_file, _open_reader, snapshot_by_uf


def transform_chunk(rows):
    return [(uf, normalized(row, uf)) for row in rows
            if (uf := row.get("sg_uf_estabelecimento")) in UFS]


def run(source: Path, data_dir: Path, *, two_pass: bool, batch_size: int,
        workers: int = 1, profiling: bool = False) -> dict:
    os.environ["PARQUET_DATA_DIR"] = str(data_dir)
    os.environ["DUCKDB_TEMP_DIRECTORY"] = str(data_dir / "duckdb-tmp")
    (data_dir / "duckdb-tmp").mkdir(parents=True, exist_ok=True)
    process = psutil.Process() if psutil else None
    stop_sampling = threading.Event()
    rss_samples = []
    def sample_memory():
        while not stop_sampling.wait(0.05):
            try:
                members = [process, *process.children(recursive=True)]
                rss_samples.append(sum(item.memory_info().rss for item in members))
            except psutil.Error:
                pass
    sampler = threading.Thread(target=sample_memory, daemon=True) if process else None
    if sampler:
        sampler.start()
    cpu0 = time.process_time()
    wall0 = time.perf_counter()
    profile = cProfile.Profile() if profiling else None
    if profile:
        profile.enable()
    phases = {}
    if two_pass:
        t = time.perf_counter()
        snapshot = snapshot_by_uf(source, encoding="latin-1", delimiter=";", ufs=sorted(UFS))
        phases["validation_and_zip_hash_seconds"] = time.perf_counter() - t
        digest = snapshot["sha256"]
    else:
        digest = _hash_file(source)
    writers = {uf: PartitionWriter(2026, 5, uf) for uf in UFS}
    buffers = {uf: [] for uf in UFS}
    counts = Counter()
    rows = 0
    try:
        t = time.perf_counter()
        def consume(transformed):
            for uf, values in transformed:
                buffers[uf].append(values)
                counts[uf] += 1
                if len(buffers[uf]) >= batch_size:
                    writers[uf].write(buffers[uf])
                    buffers[uf].clear()

        with _open_reader(source, encoding="latin-1", delimiter=";") as reader:
            if workers == 1:
                for row in reader:
                    rows += 1
                    uf = row.get("sg_uf_estabelecimento")
                    if uf in writers:
                        consume([(uf, normalized(row, uf))])
            else:
                with ProcessPoolExecutor(max_workers=workers) as pool:
                    pending = deque()
                    chunk = []
                    for row in reader:
                        rows += 1
                        chunk.append(row)
                        if len(chunk) == 2000:
                            pending.append(pool.submit(transform_chunk, chunk))
                            chunk = []
                            if len(pending) >= workers * 2:
                                consume(pending.popleft().result())
                    if chunk:
                        pending.append(pool.submit(transform_chunk, chunk))
                    while pending:
                        consume(pending.popleft().result())
        for uf in UFS:
            writers[uf].write(buffers[uf])
        phases["csv_parse_validate_normalize_write_seconds"] = time.perf_counter() - t
        t = time.perf_counter()
        if _hash_file(source) != digest:
            raise RuntimeError("Source changed during benchmark")
        phases["final_zip_hash_seconds"] = time.perf_counter() - t
        if two_pass and any(counts[uf] != snapshot["rows"][uf] for uf in UFS):
            raise RuntimeError("Two-pass counts disagree")
        t = time.perf_counter()
        published = {uf: writers[uf].publish() for uf in UFS}
        phases["deduplicate_reconcile_publish_seconds"] = time.perf_counter() - t
    except Exception:
        for writer in writers.values():
            writer.abort()
        raise
    if profile:
        profile.disable()
    stop_sampling.set()
    if sampler:
        sampler.join()
    cpu1 = time.process_time()
    result = {
        "mode": "two_csv_passes" if two_pass else "one_csv_pass",
        "transform_workers": workers,
        "source": str(source), "source_sha256": digest, "source_bytes": source.stat().st_size,
        "rows_read": rows, "rows_by_uf": dict(sorted(counts.items())),
        "rows_published": sum(item["parquet_rows"] for item in published.values()),
        "parquet_bytes": sum(item["parquet_bytes"] for item in published.values()),
        "wall_seconds": time.perf_counter() - wall0,
        "cpu_seconds": cpu1 - cpu0,
        "rss_peak_observed_bytes": max(rss_samples) if rss_samples else None,
        "rss_average_observed_bytes": int(sum(rss_samples) / len(rss_samples)) if rss_samples else None,
        "phases": {key: round(value, 3) for key, value in phases.items()},
        "profile_top": [],
    }
    if profile:
        stats = pstats.Stats(profile)
        for (filename, line, function), values in sorted(stats.stats.items(), key=lambda item: item[1][3], reverse=True)[:15]:
            result["profile_top"].append({"function": f"{Path(filename).name}:{line}:{function}",
                                           "calls": values[0], "total_seconds": round(values[3], 3)})
    connection = duckdb.connect(":memory:")
    try:
        t = time.perf_counter()
        result["query_count"] = sum(connection.execute("SELECT count(*) FROM read_parquet(?)",
                                                     [item["parquet_path"]]).fetchone()[0]
                                    for item in published.values())
        result["query_seconds"] = round(time.perf_counter() - t, 3)
    finally:
        connection.close()
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--workers", type=int, nargs="*", default=[1, 2, 4, 6])
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    report = []
    for workers in args.workers:
        output = args.output_dir / f"workers-{workers}"
        report.append(run(args.source, output, two_pass=False, batch_size=args.batch_size,
                          workers=workers, profiling=args.profile))
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
