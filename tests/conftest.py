"""Test levels are assigned by directory without importing application modules."""

import pytest


@pytest.fixture(autouse=True)
def parquet_folder(monkeypatch, tmp_path):
    """Each test gets its own data folder, so the noise key it creates never leaks between tests."""
    monkeypatch.setenv("PARQUET_DATA_DIR", str(tmp_path / "parquet-padrao"))


def pytest_collection_modifyitems(items):
    for item in items:
        if "e2e" in item.path.parts:
            item.add_marker(pytest.mark.external)
        elif "integration" in item.path.parts:
            item.add_marker(pytest.mark.integration)
        else:
            item.add_marker(pytest.mark.unit)
