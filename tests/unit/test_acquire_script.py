"""The one-command acquisition script chains the isolated services in order (SW-01)."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "acquire_month.sh"


def dry_run(*args):
    return subprocess.run(["bash", str(SCRIPT), *args], cwd=ROOT, capture_output=True, text=True,
                          env=os.environ | {"DRY_RUN": "1"}, timeout=30)


def test_downloads_then_imports_every_uf_then_removes_only_the_csv():
    result = dry_run("2026", "3")
    commands = [line for line in result.stdout.splitlines() if line.startswith("+ ")]
    assert result.returncode == 0 and len(commands) == 3
    assert "run --rm acquire" in commands[0] and "--month 03" in commands[0]
    assert "run --rm ingest-csv" in commands[1] and "--ufs todas" in commands[1]
    assert "--source-zip /data/raw/vaccination/2026/03/2026-03.zip" in commands[1]
    assert commands[2].startswith("+ rm -f -- ") and commands[2].endswith("2026-03.csv")


def test_keep_csv_skips_the_removal():
    commands = [line for line in dry_run("2026", "11", "--keep-csv").stdout.splitlines() if line.startswith("+ ")]
    assert len(commands) == 2 and not any(" rm " in line for line in commands)


@pytest.mark.parametrize("args", [("2026", "13"), ("26", "1"), ("2026",), ("2026", "1", "--apagar-tudo")])
def test_invalid_arguments_run_nothing(args):
    result = dry_run(*args)
    assert result.returncode == 2 and "+ " not in result.stdout
