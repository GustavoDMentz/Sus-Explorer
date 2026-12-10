"""Explicit operator-only indexing of curated local Markdown and text files."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys

from ...rag import KnowledgeStore
from .database import connect_migrator


def reconcile_layout(root: Path) -> None:
    """Move identical legislative references and archive stale docs without deleting history."""
    with connect_migrator() as db, db.transaction():
        for name in ("constituicao-saude.md", "lei-8080-1990.md", "lei-8142-1990.md"):
            old = f"docs/official/{name}"
            new = f"data/knowledge/legislation/{name}"
            digest = hashlib.sha256((root / new).read_bytes()).hexdigest()
            db.execute("""UPDATE knowledge_documents SET original_reference=%s
                WHERE original_reference=%s AND content_hash=%s
                  AND NOT EXISTS (SELECT 1 FROM knowledge_documents WHERE original_reference=%s)""",
                       (new, old, digest, new))
        db.execute("""UPDATE knowledge_documents SET source='legacy_project_docs'
            WHERE source='project_docs' AND original_reference LIKE 'docs/%'""")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reconcile-layout", action="store_true",
                        help="Atualiza referências legislativas idênticas e arquiva docs antigos sem excluir dados")
    parser.add_argument("root", type=Path, help="Trusted directory containing public project documents")
    parser.add_argument("files", nargs="+", type=Path, help="Explicit public files to index")
    args = parser.parse_args()
    root = args.root.resolve()
    if not root.is_dir():
        parser.error("root must be an existing directory")
    if args.reconcile_layout:
        reconcile_layout(root)
    store = KnowledgeStore()
    for path in args.files:
        try:
            status = store.index(path, root=root)
        except Exception as exc:
            print(f"ERRO ao indexar {path}: {type(exc).__name__}: {exc}", file=sys.stderr)
            raise SystemExit(1) from None
        print(f"{path}: {status}")


if __name__ == "__main__":
    main()
