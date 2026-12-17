"""Ingestion workers die with a killed importer instead of holding the lock (SW-16)."""

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# The parent fills the result pipe without reading it, prints its workers, then waits.
PARENT = textwrap.dedent("""
    import os, sys, time
    from sus_explorer.data.persistence.ingest_parquet import worker_pool
    pool = worker_pool(2)
    futures = [pool.submit(os.urandom, 4_000_000) for _ in range(8)]
    time.sleep(3)
    print(" ".join(str(pid) for pid in pool._processes), flush=True)
    time.sleep(600)
""")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    status = Path(f"/proc/{pid}/stat")
    return not (status.exists() and status.read_text().split()[2] == "Z")


@pytest.mark.skipif(sys.platform != "linux", reason="SIGKILL and /proc semantics")
def test_workers_exit_after_the_importer_is_killed():
    parent = subprocess.Popen([sys.executable, "-c", PARENT], cwd=ROOT, stdout=subprocess.PIPE,
                              text=True, env=os.environ | {"PYTHONPATH": str(ROOT)})
    try:
        workers = [int(pid) for pid in parent.stdout.readline().split()]
        assert len(workers) == 2 and all(alive(pid) for pid in workers)
        parent.send_signal(signal.SIGKILL)
        parent.wait(timeout=10)
        deadline = time.monotonic() + 15
        while any(alive(pid) for pid in workers) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not any(alive(pid) for pid in workers), "workers outlived the killed importer"
    finally:
        parent.kill()
        for pid in locals().get("workers", []):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
