"""Current PostgreSQL contracts on a disposable schema with pgvector."""
from __future__ import annotations

import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from sus_explorer.data.persistence.database import connect
from sus_explorer.data.persistence.migrate import MIGRATIONS, migrate


pytestmark = pytest.mark.skipif(os.getenv("SUS_EXPLORER_TEST_DB") != "1",
                                reason="Requires disposable PostgreSQL database")


@pytest.fixture
def database():
    schema = "foundation_test_" + uuid4().hex
    with connect() as db:
        try:
            migrate(db, schema=schema)
            db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
            db.commit()
            yield db, schema
        finally:
            db.rollback()
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
            db.commit()


def test_migrations_keep_checksums_and_reject_modified_sql(database, tmp_path):
    db, schema = database
    assert migrate(db, schema=schema) == []
    first = MIGRATIONS / "001_foundation.sql"
    (tmp_path / first.name).write_bytes(first.read_bytes())
    with pytest.raises(RuntimeError, match="missing from source"):
        migrate(db, directory=tmp_path, schema=schema)


def test_rag_vector_index_and_foreign_key(database):
    db, schema = database
    extension = db.execute("""SELECT n.nspname AS name FROM pg_extension e
        JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector'""").fetchone()["name"]
    db.execute(sql.SQL("SET search_path TO {}, {}, public").format(
        sql.Identifier(schema), sql.Identifier(extension)))
    db.commit()
    vector = "[1," + ",".join(["0"] * 1023) + "]"
    with db.transaction():
        doc = db.execute("""INSERT INTO knowledge_documents
            (title,source,source_type,original_reference,content_hash,content,embedding_model)
            VALUES ('Guia','project_docs','markdown','guia-sintetico',%s,'trecho','model-a') RETURNING id""",
            ("a" * 64,)).fetchone()["id"]
        db.execute("""INSERT INTO knowledge_chunks
            (document_id,chunk_index,content,embedding,token_count,embedding_model)
            VALUES (%s,0,'trecho',%s::vector,2,'model-a')""", (doc, vector))
    score = db.execute("SELECT 1-(embedding <=> %s::vector) AS score FROM knowledge_chunks",
                       (vector,)).fetchone()["score"]
    assert score == pytest.approx(1)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with db.transaction():
            db.execute("""INSERT INTO knowledge_chunks
                (document_id,chunk_index,content,embedding,token_count,embedding_model)
                VALUES (999999,0,'x',%s::vector,1,'model-a')""", (vector,))


def test_reader_role_cannot_write_rag_or_ingestion_metadata(database):
    db, schema = database
    for table in ("knowledge_documents", "knowledge_chunks", "datasus_ingestion_runs"):
        qualified = f'"{schema}"."{table}"'
        allowed = db.execute("SELECT has_table_privilege(%s,%s,%s) AS allowed",
                             ("sus_explorer_reader", qualified, "INSERT")).fetchone()["allowed"]
        assert allowed is False
