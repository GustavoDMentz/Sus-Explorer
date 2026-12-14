"""Opt-in real Ollama embeddings + disposable PostgreSQL/pgvector evidence response."""
from __future__ import annotations

import os
import hashlib
from uuid import uuid4

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from sus_explorer.data.persistence.database import connect
from sus_explorer.data.persistence.migrate import migrate
from sus_explorer.ollama import OllamaClient
from sus_explorer.rag import (INSUFFICIENT_CONTEXT, KnowledgeStore,
                              answer_with_context, select_context_hits)


pytestmark = pytest.mark.skipif(
    os.getenv("SUS_EXPLORER_RAG_E2E") != "1",
    reason="Set SUS_EXPLORER_RAG_E2E=1 with local models and a disposable *_test database",
)


def test_real_index_search_and_generation(monkeypatch):
    if os.getenv("SUS_EXPLORER_TEST_DB") != "1" or not os.getenv("POSTGRES_DB", "").endswith("_test"):
        pytest.skip("Disposable PostgreSQL *_test database required")
    schema = "rag_test_" + uuid4().hex
    with connect() as db:
        migrate(db, schema=schema)
    monkeypatch.setenv("POSTGRES_SCHEMA", schema)
    monkeypatch.setenv("RAG_MIN_SIMILARITY", "-1")
    reference = "guia-sintetico"
    content = "A análise mensal usa doses registradas, não pessoas vacinadas.\n\nUma partição ausente não equivale a zero doses."
    with connect() as db:
        db.execute("""INSERT INTO knowledge_documents
            (title, source, source_type, original_reference, content, content_hash,
             embedding_model, metadata, indexing_status)
            VALUES ('Guia', 'project_docs', 'markdown', %s, %s, %s, 'pending', %s, 'FAILED')""",
            (reference, content, hashlib.sha256(content.encode('utf-8')).hexdigest(),
             Jsonb({'domain': 'unclassified'})))
    client = OllamaClient()
    store = KnowledgeStore(client)
    try:
        assert store.reindex(reference) == "indexed"
        assert store.reindex(reference) == "unchanged"
        assert store.reindex(reference, rebuild=True) == "indexed"
        hits = store.search("O que significa uma partição ausente?")
        assert hits and hits[0]["original_reference"] == reference
        selected = select_context_hits(hits)
        diagnostics = {}
        answer = answer_with_context(client, "O que significa uma partição ausente?", {}, selected, diagnostics)
        assert reference + "#chunk-" not in answer
        assert diagnostics["used_citation_ids"]
        assert answer != INSUFFICIENT_CONTEXT
    finally:
        with connect() as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
