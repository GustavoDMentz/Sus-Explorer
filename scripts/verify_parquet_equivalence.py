"""Exact multiset comparison of two benchmark Parquet outputs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb


def files(root: Path) -> list[str]:
    values = sorted(str(path) for path in root.glob("ano=*/mes=*/uf=*/*.parquet"))
    if not values:
        raise ValueError(f"No Parquet files under {root}")
    return values


def compare(left: Path, right: Path, temp: Path) -> dict:
    a, b = files(left), files(right)
    if len(a) != len(b):
        raise ValueError("Different partition counts")
    temp.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(":memory:") as db:
        db.execute("SET threads=2")
        db.execute("SET memory_limit='4GB'")
        db.execute("SET temp_directory=?", [str(temp)])
        left_only = db.execute("""SELECT count(*) FROM (
            SELECT * FROM read_parquet(?, hive_partitioning=false)
            EXCEPT ALL SELECT * FROM read_parquet(?, hive_partitioning=false))""",
            [a, b]).fetchone()[0]
        right_only = db.execute("""SELECT count(*) FROM (
            SELECT * FROM read_parquet(?, hive_partitioning=false)
            EXCEPT ALL SELECT * FROM read_parquet(?, hive_partitioning=false))""",
            [b, a]).fetchone()[0]
        count_a = db.execute("SELECT count(*) FROM read_parquet(?)", [a]).fetchone()[0]
        count_b = db.execute("SELECT count(*) FROM read_parquet(?)", [b]).fetchone()[0]
    return {"left_rows": count_a, "right_rows": count_b,
            "left_only": left_only, "right_only": right_only,
            "equivalent": left_only == right_only == 0}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    parser.add_argument("temp", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.left, args.right, args.temp), indent=2))


if __name__ == "__main__":
    main()
