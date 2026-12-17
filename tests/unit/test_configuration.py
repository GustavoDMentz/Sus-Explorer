"""Every setting the code reads is documented, and invalid session settings stop the start (SW-10)."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [*(ROOT / "sus_explorer").rglob("*.py"), ROOT / "app.py"]
# Literal names passed to os.getenv, os.environ.get/[...] and the validated readers.
READ = re.compile(r"""(?:os\.getenv|os\.environ\.get|os\.environ\[|_integer_setting|_bounded_setting)\(?\s*["']([A-Z][A-Z0-9_]+)["']""")
# Read by the test harness or the operating system, not settings an operator chooses.
NOT_SETTINGS = {"SUS_EXPLORER_TEST_DB", "HOME", "PATH"}


def documented() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", text, re.M))


def test_every_setting_read_by_the_code_is_in_env_example():
    read = {name for path in SOURCES for name in READ.findall(path.read_text(encoding="utf-8"))}
    missing = sorted(read - documented() - NOT_SETTINGS)
    assert not missing, f"documente em .env.example: {missing}"


@pytest.mark.parametrize("value, message", [("0", "entre 1 e 1440"), ("-5", "entre 1 e 1440"),
                                            ("trinta", "inteiro"), ("100000", "entre 1 e 1440")])
def test_invalid_session_settings_stop_the_start(monkeypatch, value, message):
    from sus_explorer.auth import _bounded_setting

    monkeypatch.setenv("SUS_SESSION_IDLE_MINUTES", value)
    with pytest.raises(ValueError, match=message):
        _bounded_setting("SUS_SESSION_IDLE_MINUTES", 30, 1, 1440)


def test_session_settings_default_when_unset(monkeypatch):
    from sus_explorer.auth import _bounded_setting

    monkeypatch.delenv("SUS_SESSION_MAX_HOURS", raising=False)
    assert _bounded_setting("SUS_SESSION_MAX_HOURS", 8, 1, 72) == 8


def test_declared_version_has_release_notes():
    # SW-34: every version that reaches users says what changed and what to do.
    from sus_explorer import __version__

    notes = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^## {re.escape(__version__)}$", notes, re.M), f"CHANGELOG.md sem a versão {__version__}"
