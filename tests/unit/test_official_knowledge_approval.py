"""SUS-19: a downloaded legal text is only published after its digest is approved."""
import hashlib

import pytest

from sus_explorer.data.persistence import ingest_official_knowledge as module

RAW = b"<html><body><div class='texto'>texto oficial</div></body></html>"
DIGEST = hashlib.sha256(RAW).hexdigest()


class Db:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def transaction(self):
        return self

    def execute(self, sql, values=()):
        self.log.append(" ".join(sql.split()))
        return self

    def fetchone(self):
        last = self.log[-1]
        if "count(*)" in last:
            return {"n": 3}
        if "FOR UPDATE" in last:
            return {"id": 9, "indexing_status": "READY", "embedding_model": "m@d", "original_sha256": DIGEST}
        return None


@pytest.fixture
def staged(monkeypatch):
    log = []
    monkeypatch.setattr(module, "SOURCES", {"lei-8142-1990": ("https://example.invalid/lei", "Lei", 1)})
    monkeypatch.setattr(module, "_download", lambda url: RAW)
    monkeypatch.setattr(module, "_official_text", lambda raw, norm: "Art. 1º Texto.")
    monkeypatch.setattr(module, "legal_chunks", lambda content: [(content, {})])
    store = type("Store", (), {"identity": "m@d", "reindex": lambda self, ref: "indexed"})()
    monkeypatch.setattr(module, "KnowledgeStore", lambda: store)
    monkeypatch.setattr(module, "connect_indexer", lambda: Db(log))
    return log


def published(log):
    return [sql for sql in log if "SET source='project_docs' WHERE id" in sql]


def test_unapproved_text_is_staged_but_never_published(staged):
    module.ingest(frozenset())
    assert any("INSERT INTO knowledge_documents" in sql for sql in staged)
    assert not published(staged)


def test_approved_digest_is_published(staged):
    module.ingest(frozenset({DIGEST}))
    assert published(staged)


def test_approval_of_another_digest_publishes_nothing(staged):
    module.ingest(frozenset({"0" * 64}))
    assert not published(staged)
