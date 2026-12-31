"""CLI: index a directory of documents.

    python -m mamscn.knowledge.ingest knowledge/
    python -m mamscn.knowledge.ingest knowledge/ --force --prune
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .documents import discover, load_document
from .embed import get_embedder
from .index import KnowledgeIndex

log = logging.getLogger("mamscn.knowledge.ingest")


def ingest_directory(
    root: Path, index: KnowledgeIndex, force: bool = False, prune: bool = False
) -> dict[str, int]:
    paths = discover(root)
    if not paths:
        raise SystemExit(f"no markdown documents under {root}")

    seen: set[str] = set()
    chunks = 0
    changed = 0
    for path in paths:
        doc = load_document(path)
        if doc.doc_id in seen:
            # Two files claiming one doc_id would silently overwrite each
            # other; refuse rather than index whichever came last.
            raise SystemExit(f"duplicate doc_id {doc.doc_id!r} at {path}")
        seen.add(doc.doc_id)
        written = index.ingest(doc, force=force)
        if written:
            changed += 1
            chunks += written

    removed = index.delete_missing(seen) if prune else 0
    index.commit()

    stats = {"documents": len(paths), "changed": changed,
             "chunks": chunks, "removed": removed}
    log.info("ingest complete: %s", stats)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Index runbooks and incident reports")
    parser.add_argument("root", type=Path, nargs="?", default=Path("knowledge"))
    parser.add_argument("--force", action="store_true",
                        help="re-embed even when the content hash is unchanged")
    parser.add_argument("--prune", action="store_true",
                        help="delete indexed documents whose source file is gone")
    parser.add_argument("--backend", default=None, help="override EMBEDDING_BACKEND")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    embedder = get_embedder(args.backend)
    log.info("embedding backend: %s (%d dimensions)", embedder.name, embedder.dim)
    if embedder.name.startswith("hashing"):
        log.warning(
            "hashing backend is lexical only; install sentence-transformers and "
            "set EMBEDDING_BACKEND=sentence-transformers for semantic retrieval"
        )

    with KnowledgeIndex(embedder=embedder) as index:
        try:
            stats = ingest_directory(args.root, index, args.force, args.prune)
        except Exception:
            index.rollback()
            raise
    print(stats)


if __name__ == "__main__":
    main()
