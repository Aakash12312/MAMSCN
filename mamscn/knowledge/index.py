"""Write parsed documents and their chunks into PostgreSQL."""
from __future__ import annotations

import logging

import psycopg

from ..config import pg_dsn
from .chunk import Chunk, chunk_document
from .documents import SourceDocument
from .embed import Embedder, get_embedder

log = logging.getLogger("mamscn.knowledge.index")


def _vector_literal(values: list[float]) -> str:
    """pgvector accepts its own text form: '[0.1,0.2,...]'."""
    return "[" + ",".join(f"{v:.6f}" for v in values) + "]"


class KnowledgeIndex:
    def __init__(self, dsn: str | None = None, embedder: Embedder | None = None) -> None:
        self._conn = psycopg.connect(dsn or pg_dsn(), autocommit=False)
        self.embedder = embedder or get_embedder()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "KnowledgeIndex":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def cursor(self) -> psycopg.Cursor:
        return self._conn.cursor()

    # ------------------------------------------------------------- ingest
    def is_unchanged(self, doc: SourceDocument) -> bool:
        """Skip re-embedding a file whose content and metadata are identical."""
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT content_hash FROM documents WHERE doc_id = %s", (doc.doc_id,)
            )
            row = cur.fetchone()
        return bool(row) and row[0] == doc.content_hash

    def upsert_document(self, doc: SourceDocument, chunks: list[Chunk]) -> int:
        """Replace a document and all of its chunks. Returns chunks written."""
        vectors = self.embedder.encode([c.content for c in chunks]) if chunks else []

        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO documents (doc_id, title, kind, device_type, vendor,
                                       scope, status, revision, source_path,
                                       content_hash, detectors, attributes,
                                       ingested_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())
                ON CONFLICT (doc_id) DO UPDATE SET
                    title = EXCLUDED.title, kind = EXCLUDED.kind,
                    device_type = EXCLUDED.device_type, vendor = EXCLUDED.vendor,
                    scope = EXCLUDED.scope, status = EXCLUDED.status,
                    revision = EXCLUDED.revision, source_path = EXCLUDED.source_path,
                    content_hash = EXCLUDED.content_hash,
                    detectors = EXCLUDED.detectors, attributes = EXCLUDED.attributes,
                    ingested_at = now()
                """,
                (doc.doc_id, doc.title, doc.kind, doc.device_type, doc.vendor,
                 doc.scope, doc.status, doc.revision, doc.source_path,
                 doc.content_hash, doc.detectors,
                 psycopg.types.json.Jsonb(doc.attributes)),
            )
            # Chunk boundaries move when a document is edited, so replace the
            # whole set rather than trying to match old ordinals to new ones.
            cur.execute("DELETE FROM doc_chunks WHERE doc_id = %s", (doc.doc_id,))

            for chunk, vector in zip(chunks, vectors):
                cur.execute(
                    """
                    INSERT INTO doc_chunks (doc_id, ordinal, heading, heading_path,
                                            content, token_estimate, embedding)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (chunk.doc_id, chunk.ordinal, chunk.heading, chunk.heading_path,
                     chunk.content, chunk.token_estimate, _vector_literal(vector)),
                )
        return len(chunks)

    def ingest(self, doc: SourceDocument, force: bool = False) -> int:
        if not force and self.is_unchanged(doc):
            log.info("unchanged, skipping: %s", doc.doc_id)
            return 0
        written = self.upsert_document(doc, chunk_document(doc))
        log.info("indexed %s (%d chunks)", doc.doc_id, written)
        return written

    def delete_missing(self, present_ids: set[str]) -> int:
        """Remove documents whose source file is gone, so the index matches disk."""
        if not present_ids:
            return 0
        with self._conn.cursor() as cur:
            cur.execute(
                "DELETE FROM documents WHERE doc_id <> ALL(%s)", (list(present_ids),)
            )
            return cur.rowcount

    def stats(self) -> dict[str, int]:
        with self._conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM documents")
            documents = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM doc_chunks")
            chunks = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM doc_chunks WHERE embedding IS NULL")
            unembedded = cur.fetchone()[0]
        return {"documents": documents, "chunks": chunks, "unembedded": unembedded}
