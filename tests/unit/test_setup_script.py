"""scripts/setup.sh prepares a fresh install and never overwrites an existing .env (SW-31)."""

import re
import shutil
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def prepared(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "setup.sh", tmp_path / "scripts" / "setup.sh")
    shutil.copy(ROOT / ".env.example", tmp_path / ".env.example")
    return tmp_path


def run(folder):
    return subprocess.run(["bash", "scripts/setup.sh"], cwd=folder, capture_output=True, text=True, timeout=30)


def test_fresh_install_gets_random_secrets_private_env_and_folders(tmp_path):
    folder = prepared(tmp_path)
    assert run(folder).returncode == 0
    env = (folder / ".env").read_text()
    passwords = re.findall(r"^POSTGRES_(?:[A-Z]+_)?PASSWORD=(.*)$", env, re.M)
    assert len(passwords) == 6 and all(re.fullmatch(r"[0-9a-f]{32}", value) for value in passwords)
    assert len(set(passwords)) == 6
    assert "SUS_CELL_KEY_SECRET" not in env  # the noise key is created with the data, not configured
    assert stat.S_IMODE((folder / ".env").stat().st_mode) == 0o600
    assert all((folder / "data" / name).is_dir() for name in ("raw", "parquet", "staging/duckdb-tmp"))


def test_existing_env_is_never_overwritten(tmp_path):
    folder = prepared(tmp_path)
    (folder / ".env").write_text("POSTGRES_PASSWORD=minha-senha\n")
    result = run(folder)
    assert result.returncode == 0 and "já existe" in result.stdout
    assert (folder / ".env").read_text() == "POSTGRES_PASSWORD=minha-senha\n"
