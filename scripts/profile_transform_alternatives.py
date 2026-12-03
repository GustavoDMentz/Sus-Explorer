"""Compare contract-equivalent transform paths on the same official CSV excerpt."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import pyarrow as pa
import pyarrow.csv as pacsv

from sus_explorer.data.persistence.immunization_transform import project


def rows_csv(path: Path):
    with path.open("r", encoding="latin-1", newline="") as file:
        yield from csv.DictReader(file, delimiter=";")


def rows_arrow(path: Path):
    with path.open("r", encoding="latin-1", newline="") as file:
        fields = next(csv.reader(file, delimiter=";"))
    reader = pacsv.open_csv(path, read_options=pacsv.ReadOptions(block_size=4 * 1024 * 1024,
                                                                  encoding="latin1"),
                             parse_options=pacsv.ParseOptions(delimiter=";"),
                             convert_options=pacsv.ConvertOptions(
                                 column_types={name: pa.string() for name in fields}))
    try:
        for batch in reader:
            yield from batch.to_pylist()
    finally:
        reader.close()


def transform_chunk(rows, optimized):
    digest = hashlib.sha256()
    counts = Counter()
    for row in rows:
        uf = row["sg_uf_estabelecimento"]
        key, payload, projection = project(row, uf, csv_source=optimized)
        counts[uf] += 1
        digest.update(json.dumps((key, payload, projection.application_date.isoformat()),
                                 ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return len(rows), dict(counts), digest.hexdigest()


def chunks(source, size=1000):
    chunk = []
    for row in source:
        chunk.append(row)
        if len(chunk) == size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk


def run(path, *, mode, workers=1):
    started = time.perf_counter()
    cpu = time.process_time()
    optimized = mode != "generic"
    source = rows_arrow(path) if mode == "arrow_parse" else rows_csv(path)
    if mode == "processes":
        with ProcessPoolExecutor(max_workers=workers) as pool:
            outputs = list(pool.map(transform_chunk, chunks(source),
                                    (True for _ in range(100000)), chunksize=1))
    elif mode == "threads":
        with ThreadPoolExecutor(max_workers=workers) as pool:
            outputs = list(pool.map(transform_chunk, chunks(source),
                                    (True for _ in range(100000))))
    else:
        outputs = [transform_chunk(chunk, optimized) for chunk in chunks(source)]
    return {
        "mode": mode, "workers": workers, "rows": sum(item[0] for item in outputs),
        "counts": dict(sorted(sum((Counter(item[1]) for item in outputs), Counter()).items())),
        "digest": hashlib.sha256("".join(item[2] for item in outputs).encode()).hexdigest(),
        "wall_seconds": round(time.perf_counter() - started, 3),
        "parent_cpu_seconds": round(time.process_time() - cpu, 3),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    results = [run(args.source, mode="generic"), run(args.source, mode="flat_json"),
               run(args.source, mode="arrow_parse")]
    for count in (2, 4, 6):
        results.append(run(args.source, mode="threads", workers=count))
    for count in (2, 4, 6):
        results.append(run(args.source, mode="processes", workers=count))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
