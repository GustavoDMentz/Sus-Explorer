"""Test levels are assigned by directory without importing application modules."""

import os

import pytest


@pytest.fixture(autouse=True)
def cell_key_secret(monkeypatch):
    """Ingestion requires the perturbation secret; tests use a fixed, obviously fake one."""
    monkeypatch.setenv("SUS_CELL_KEY_SECRET",
                       os.environ.get("SUS_CELL_KEY_SECRET") or "segredo-de-teste-" + "0" * 32)


def pytest_collection_modifyitems(items):
    for item in items:
        if "e2e" in item.path.parts:
            item.add_marker(pytest.mark.external)
        elif "integration" in item.path.parts:
            item.add_marker(pytest.mark.integration)
        else:
            item.add_marker(pytest.mark.unit)
