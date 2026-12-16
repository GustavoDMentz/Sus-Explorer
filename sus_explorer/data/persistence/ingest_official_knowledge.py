"""Operator-only import of complete official norms into versioned PostgreSQL RAG."""
from __future__ import annotations

import argparse
import hashlib
import re
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup, NavigableString, Tag
from psycopg.types.json import Jsonb

from ...rag import KnowledgeStore, legal_chunks
from .database import connect_indexer


SOURCES = {
    "constituicao-1988": (
        "https://www2.camara.leg.br/legin/fed/consti/1988/constituicao-1988-5-outubro-1988-322142-normaatualizada-pl.html",
        "Constituição da República Federativa do Brasil de 1988", 250),
    "lei-8080-1990": (
        "https://www2.camara.leg.br/legin/fed/lei/1990/lei-8080-19-setembro-1990-365093-normaatualizada-pl.html",
        "Lei nº 8.080, de 19 de setembro de 1990", 40),
    "lei-8142-1990": (
        "https://www2.camara.leg.br/legin/fed/lei/1990/lei-8142-28-dezembro-1990-366031-publicacaooriginal-1-pl.html",
        "Lei nº 8.142, de 28 de dezembro de 1990", 7),
}


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _official_text(raw: bytes, norm_id: str) -> str:
    soup = BeautifulSoup(raw, "html.parser")
    root = soup.select_one("div.texto") if norm_id == "lei-8142-1990" else soup.body
    if root is None:
        raise ValueError("Estrutura do documento oficial desconhecida")
    blocks = []
    for child in root.children:
        if isinstance(child, NavigableString):
            value = _normalize(str(child))
        elif isinstance(child, Tag):
            if child.name in {"script", "style", "br", "iframe"}:
                continue
            value = _normalize(child.get_text(" ", strip=True))
        else:
            continue
        if value:
            blocks.append(value)
    content = "\n\n".join(blocks)
    # Guard against a changed government template silently yielding a fragment.
    expected_articles = SOURCES[norm_id][2]
    article_count = len(re.findall(r"(?mi)^Art\.\s*\d+", content))
    if article_count < expected_articles or len(content) < (200_000 if norm_id == "constituicao-1988" else
                                                      30_000 if norm_id == "lei-8080-1990" else 3_000):
        raise ValueError("Texto oficial incompleto ou estrutura alterada")
    prepared = legal_chunks(content)
    if "".join(part for part, _ in prepared) != content:
        raise RuntimeError("Segmentação jurídica incompleta")
    return content


MAX_SOURCE_BYTES = 3_000_000


def _download(url: str) -> bytes:
    # Streamed so that the size limit applies before the body is held in memory.
    with requests.get(url, timeout=(5, 35), allow_redirects=False, stream=True,
                      headers={"User-Agent": "SUS-Explorer-document-ingest/1.0"}) as response:
        if response.status_code != 200:
            raise RuntimeError("Fonte oficial indisponível")
        body = bytearray()
        for chunk in response.iter_content(65536):
            body += chunk
            if len(body) > MAX_SOURCE_BYTES:
                raise RuntimeError("Fonte oficial excedeu o limite")
    return bytes(body)


def ingest(approved: frozenset[str] = frozenset()) -> None:
    """Stage the official texts; publish only the source digests a person approved."""
    store = KnowledgeStore()
    prepared = []
    for norm_id, (url, title, _minimum_articles) in SOURCES.items():
        raw = _download(url)
        content = _official_text(raw, norm_id)
        source_hash = hashlib.sha256(raw).hexdigest()
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        reference = f"official:{norm_id}:{source_hash}"
        prepared.append((norm_id, url, title, raw, content, source_hash, content_hash, reference))
        print(f"{norm_id}: fonte validada, {len(content)} caracteres, {len(legal_chunks(content))} trechos")

    # Staged versions are invisible to the reader. Existing documents and their
    # embeddings remain intact until every new version has been indexed.
    for norm_id, url, title, raw, content, source_hash, content_hash, reference in prepared:
        with connect_indexer() as db, db.transaction():
            existing = db.execute("SELECT id, content_hash, original_sha256 FROM knowledge_documents WHERE original_reference=%s",
                                  (reference,)).fetchone()
            if existing:
                if existing["content_hash"] != content_hash or existing["original_sha256"] != source_hash:
                    raise RuntimeError("Versão documental persistida diverge da fonte")
            else:
                metadata = {
                    "domain": "public_health", "norm_id": norm_id,
                    "display_title": title, "organization": "Câmara dos Deputados",
                    "reference_url": url, "source_url": url,
                    "source_sha256": source_hash, "verification_status": "verified_original",
                    "source_version": "texto_original" if norm_id == "lei-8142-1990" else "texto_atualizado",
                    "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
                    "chunk_strategy": "legal_blocks_v1", "rag_chunk_size": 1600,
                }
                db.execute("""INSERT INTO knowledge_documents
                    (title, source, source_type, original_reference, content_hash, content,
                     embedding_model, indexing_status, metadata, original_bytes, original_sha256)
                    VALUES (%s,'staging_project_docs','text',%s,%s,%s,%s,'FAILED',%s::jsonb,%s,%s)""",
                    (title, reference, content_hash, content, store.identity,
                     Jsonb(metadata), raw, source_hash))
        status = store.reindex(reference)
        print(f"{norm_id}: {status}")

    pending = [item for item in prepared if item[5] not in approved]
    prepared = [item for item in prepared if item[5] in approved]
    for norm_id, _url, _title, _raw, _content, source_hash, _content_hash, reference in pending:
        print(f"{norm_id}: preparado, ainda não publicado. Revise o texto ({reference}) "
              f"e publique com --approve {source_hash}")
    if not prepared:
        return

    with connect_indexer() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(91627136)")
        for norm_id, _url, _title, _raw, _content, source_hash, _content_hash, reference in prepared:
            row = db.execute("""SELECT id, indexing_status, embedding_model, original_sha256
                FROM knowledge_documents WHERE original_reference=%s FOR UPDATE""", (reference,)).fetchone()
            count = db.execute("SELECT count(*) AS n FROM knowledge_chunks WHERE document_id=%s AND embedding_model=%s",
                               (row["id"], store.identity)).fetchone()["n"]
            if row["indexing_status"] != "READY" or row["embedding_model"] != store.identity or \
                    row["original_sha256"] != source_hash or count == 0:
                raise RuntimeError("Versão documental não indexada; promoção cancelada")
            db.execute("""UPDATE knowledge_documents SET source='archived_project_docs'
                WHERE source='project_docs' AND metadata->>'norm_id'=%s AND id<>%s""",
                (norm_id, row["id"]))
            # The older curated records have no norm_id; archive by their
            # immutable, historical reference without deleting their chunks.
            legacy = {"constituicao-1988": "constituicao-saude.md",
                      "lei-8080-1990": "lei-8080-1990.md",
                      "lei-8142-1990": "lei-8142-1990.md"}[norm_id]
            db.execute("""UPDATE knowledge_documents SET source='archived_project_docs'
                WHERE source='project_docs' AND original_reference=%s""",
                (f"data/knowledge/legislation/{legacy}",))
            db.execute("UPDATE knowledge_documents SET source='project_docs' WHERE id=%s", (row["id"],))
    print(f"{len(prepared)} versão(ões) integral(is) publicada(s); anteriores preservadas")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approve", action="append", default=[], metavar="SHA256",
                        help="SHA-256 da fonte revisada; repita para cada documento")
    ingest(frozenset(value.strip().lower() for value in parser.parse_args(argv).approve))


if __name__ == "__main__":
    main()
