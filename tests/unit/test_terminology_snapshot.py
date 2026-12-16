"""SUS-20: terminology comes from a verified, versioned snapshot; never from the network."""
import io
import json

import pytest

from sus_explorer import terminology as module
from sus_explorer.terminology import (ImmunobiologicalTerminology, SNAPSHOT_FILE,
                                      TerminologyIntegrityError)


class FakeRaw(io.BytesIO):
    """urllib3 raw stream: read() accepts decode_content."""

    def read(self, amt=-1, decode_content=None):
        return super().read(amt)


@pytest.fixture
def snapshot(tmp_path):
    path = tmp_path / "snapshot.json"
    path.write_bytes(SNAPSHOT_FILE.read_bytes())
    return path


def test_versioned_snapshot_is_verified_and_used_offline(snapshot, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("a aplicação não deve baixar terminologia")
    monkeypatch.setattr(module.requests, "get", no_network)
    store = ImmunobiologicalTerminology(snapshot)
    assert len(store.load()["concepts"]) >= module.MIN_CONCEPTS
    assert store.lookup("33")["official_display"]
    manifest = json.loads(snapshot.read_text())["manifest"]
    assert {source["url"] for source in manifest["sources"]} == {module.MS_VALUESET_URL, module.GO_CODESYSTEM_URL}
    assert manifest["retrieved_at_utc"] and manifest["sha256"]


@pytest.mark.parametrize("tamper", [
    lambda d: d["payload"]["concepts"]["33"].update(official_display="Vacina adulterada"),
    lambda d: d["manifest"].update(sha256="0" * 64),
    lambda d: d.pop("manifest"),
])
def test_altered_snapshot_is_refused(snapshot, tamper):
    document = json.loads(snapshot.read_text())
    tamper(document)
    snapshot.write_text(json.dumps(document))
    with pytest.raises(TerminologyIntegrityError):
        ImmunobiologicalTerminology(snapshot).load()


def test_failed_update_keeps_the_previous_snapshot(snapshot, monkeypatch):
    before = snapshot.read_bytes()
    store = ImmunobiologicalTerminology(snapshot)

    def offline():
        raise ConnectionError("fonte indisponível")
    monkeypatch.setattr(store, "_download_and_merge", offline)
    with pytest.raises(ConnectionError):
        store.refresh()
    monkeypatch.setattr(store, "_download_and_merge", lambda: {"concepts": {}})
    with pytest.raises(TerminologyIntegrityError):
        store.refresh()
    assert snapshot.read_bytes() == before
    assert store.load()["concepts"]


def test_update_that_loses_concepts_needs_review(snapshot, monkeypatch):
    store = ImmunobiologicalTerminology(snapshot)
    concepts = dict(list(store.load()["concepts"].items())[:module.MIN_CONCEPTS])
    payload = {**store.load(), "concepts": concepts}
    monkeypatch.setattr(store, "_download_and_merge", lambda: payload)
    with pytest.raises(TerminologyIntegrityError, match="allow-shrink"):
        store.refresh()
    assert store.refresh(allow_shrink=True)["concept_count"] == module.MIN_CONCEPTS
    assert len(ImmunobiologicalTerminology(snapshot).load()["concepts"]) == module.MIN_CONCEPTS


def test_response_size_is_limited(monkeypatch):
    class Response:
        raw = FakeRaw(b"x" * (module.MAX_RESPONSE_BYTES + 10))

        def raise_for_status(self):
            pass

        def close(self):
            pass
    monkeypatch.setattr(module.requests, "get", lambda *a, **k: Response())
    with pytest.raises(ValueError, match="limite"):
        module._request_json("https://example.org/x")


def test_vaccine_filter_fails_closed_without_verified_terminology(monkeypatch):
    from sus_explorer import duckdb_executor

    def broken(_text):
        raise TerminologyIntegrityError("adulterado")
    monkeypatch.setattr(duckdb_executor.terminology, "resolve_text", broken)
    with pytest.raises(RuntimeError, match="não pode ser aplicado"):
        duckdb_executor._vaccine_codes("influenza", [])
