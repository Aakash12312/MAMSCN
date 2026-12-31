"""Hybrid retrieval: PostgreSQL full-text plus vector similarity.

Neither half is sufficient alone. Lexical search nails exact terms -- OID
names, metric names, "ifInErrors" -- and misses paraphrase. Vector search
handles paraphrase and misses rare literal tokens. Network documentation is
full of rare literal tokens, so the lexical half carries more weight here than
it would on general prose.

The two result lists are fused with Reciprocal Rank Fusion, which combines
rankings without needing the two scores to be on a comparable scale -- they
are not, and normalizing them against each other invents a precision that is
not there.

Authorization and metadata filters are applied *inside* the SQL, before
ranking, not to the results afterwards. A document the caller may not see
should never influence what comes back.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .index import _vector_literal

# RRF constant. 60 is the value from the original paper and is not sensitive.
RRF_K = 60

_TERM = re.compile(r"[A-Za-z0-9_.]+")


def to_or_query(query: str) -> str | None:
    """Build an OR tsquery from a natural-language question.

    websearch_to_tsquery ANDs its terms, so "why would a server get slow with
    errors on its uplink" requires every one of those words in a single chunk
    and matches nothing. ORing the terms and letting ts_rank do the ordering
    is what makes the lexical half contribute on question-shaped queries --
    which is how an operator and an agent both actually ask.

    A quoted phrase keeps websearch semantics; see `search`.
    """
    terms = [t.lower() for t in _TERM.findall(query) if len(t) > 1]
    if not terms:
        return None
    # The tokenizer already dropped anything that is not alphanumeric, '_' or
    # '.', so the terms cannot carry tsquery operators.
    return " | ".join(terms)


@dataclass
class Filters:
    kind: str | None = None                 # 'runbook' | 'incident'
    device_type: str | None = None
    vendor: str | None = None
    status: str | None = None               # e.g. 'approved' in production
    detectors: list[str] = field(default_factory=list)

    def sql(self, params: list[Any]) -> str:
        clauses: list[str] = []
        if self.kind:
            clauses.append("d.kind = %s")
            params.append(self.kind)
        if self.device_type:
            # 'generic' documents apply to every device type.
            clauses.append("(d.device_type = %s OR d.device_type = 'generic')")
            params.append(self.device_type)
        if self.vendor:
            clauses.append("(d.vendor = %s OR d.vendor = 'any')")
            params.append(self.vendor)
        if self.status:
            clauses.append("d.status = %s")
            params.append(self.status)
        if self.detectors:
            clauses.append("d.detectors && %s")
            params.append(self.detectors)
        return (" AND " + " AND ".join(clauses)) if clauses else ""


@dataclass
class Hit:
    doc_id: str
    title: str
    kind: str
    status: str
    heading_path: str
    content: str
    score: float
    lexical_rank: int | None = None
    vector_rank: int | None = None

    def citation(self) -> str:
        """What a report quotes. Always identifies the document and section."""
        marker = "" if self.status == "approved" else f" [{self.status}]"
        return f"{self.doc_id}{marker} :: {self.heading_path}"


def _lexical(cur, query: str, filters: Filters, limit: int) -> list[dict]:
    """Lexical candidates.

    A query containing a double quote is passed to websearch_to_tsquery, which
    honours phrase search. Everything else becomes an OR query for recall.
    """
    if '"' in query:
        tsquery_sql = "websearch_to_tsquery('english', %s)"
        term = query
    else:
        or_query = to_or_query(query)
        if or_query is None:
            return []
        tsquery_sql = "to_tsquery('english', %s)"
        term = or_query

    params: list[Any] = [term]
    where = filters.sql(params)
    params.append(limit)
    cur.execute(
        f"""
        SELECT c.chunk_id, c.doc_id, c.heading_path, c.content,
               d.title, d.kind, d.status,
               ts_rank(c.tsv, {tsquery_sql}) AS rank
          FROM doc_chunks c
          JOIN documents d ON d.doc_id = c.doc_id
         WHERE c.tsv @@ {tsquery_sql} {where}
         ORDER BY rank DESC
         LIMIT %s
        """,
        # Order: ts_rank's query, the WHERE clause's query, filters, limit.
        [params[0], params[0], *params[1:]],
    )
    return cur.fetchall()


def _vector(cur, embedding: list[float], filters: Filters, limit: int) -> list[dict]:
    literal = _vector_literal(embedding)
    params: list[Any] = [literal]
    where = filters.sql(params)
    params.append(limit)
    cur.execute(
        f"""
        SELECT c.chunk_id, c.doc_id, c.heading_path, c.content,
               d.title, d.kind, d.status,
               1 - (c.embedding <=> %s::vector) AS similarity
          FROM doc_chunks c
          JOIN documents d ON d.doc_id = c.doc_id
         WHERE c.embedding IS NOT NULL {where}
         ORDER BY c.embedding <=> %s::vector
         LIMIT %s
        """,
        [params[0], *params[1:-1], literal, params[-1]],
    )
    return cur.fetchall()


def search(
    conn: psycopg.Connection,
    query: str,
    embedder,
    filters: Filters | None = None,
    limit: int = 5,
    candidates: int = 20,
) -> list[Hit]:
    """Hybrid search. Returns at most `limit` fused hits."""
    filters = filters or Filters()
    if not query.strip():
        return []

    embedding = embedder.encode([query])[0]

    with conn.cursor(row_factory=dict_row) as cur:
        lexical = _lexical(cur, query, filters, candidates)
        vector = _vector(cur, embedding, filters, candidates)

    fused: dict[Any, dict[str, Any]] = {}

    def add(rows: list[dict], key: str) -> None:
        for rank, row in enumerate(rows, start=1):
            entry = fused.setdefault(
                row["chunk_id"], {"row": row, "score": 0.0,
                                  "lexical_rank": None, "vector_rank": None}
            )
            entry["score"] += 1.0 / (RRF_K + rank)
            entry[key] = rank

    add(lexical, "lexical_rank")
    add(vector, "vector_rank")

    ordered = sorted(fused.values(), key=lambda e: e["score"], reverse=True)[:limit]
    return [
        Hit(
            doc_id=e["row"]["doc_id"],
            title=e["row"]["title"],
            kind=e["row"]["kind"],
            status=e["row"]["status"],
            heading_path=e["row"]["heading_path"],
            content=e["row"]["content"],
            score=round(e["score"], 6),
            lexical_rank=e["lexical_rank"],
            vector_rank=e["vector_rank"],
        )
        for e in ordered
    ]
