"""Check or rebuild the derived vector index from PostgreSQL documents."""
from __future__ import annotations

import argparse

from ...rag import KnowledgeStore
from .database import connect_migrator


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rebuild", action="store_true",
                        help="Refaz todos os vetores a partir dos documentos no PostgreSQL")
    args = parser.parse_args()
    store = KnowledgeStore()
    with connect_migrator() as db:
        rows = db.execute("SELECT original_reference FROM knowledge_documents WHERE source='project_docs' ORDER BY id").fetchall()
    for row in rows:
        reference = row["original_reference"]
        print(f"{reference}: {store.reindex(reference, rebuild=args.rebuild)}")


if __name__ == "__main__":
    main()
