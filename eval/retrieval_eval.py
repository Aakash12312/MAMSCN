"""Measure retrieval over the fixed question set.

    python -m eval.retrieval_eval --k 5

Reports Recall@K (did any expected document appear in the top K), MRR, and
the per-question detail. Also reports each retrieval mode separately, so the
hybrid has to justify itself against lexical-only and vector-only rather than
being assumed better.

Read the numbers with the corpus in mind: the documents are synthetic and were
written from the same detector semantics the questions describe. This measures
that the pipeline works, not that retrieval would work on real runbooks.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.retrieval_questions import QUESTIONS            # noqa: E402
from mamscn.config import pg_dsn                          # noqa: E402
from mamscn.knowledge.embed import get_embedder           # noqa: E402
from mamscn.knowledge.search import (                     # noqa: E402
    Filters,
    _lexical,
    _vector,
    search,
)


def _ids(rows) -> list[str]:
    seen: list[str] = []
    for row in rows:
        if row["doc_id"] not in seen:
            seen.append(row["doc_id"])
    return seen


def evaluate(conn, embedder, k: int) -> dict:
    modes = {"lexical": [], "vector": [], "hybrid": []}
    detail = []

    for question in QUESTIONS:
        expected = set(question["expected"])

        with conn.cursor(row_factory=dict_row) as cur:
            lexical = _ids(_lexical(cur, question["query"], Filters(), 20))
            vector = _ids(_vector(cur, embedder.encode([question["query"]])[0],
                                  Filters(), 20))
        hybrid = []
        for hit in search(conn, question["query"], embedder, limit=k * 3):
            if hit.doc_id not in hybrid:
                hybrid.append(hit.doc_id)

        row = {"id": question["id"], "query": question["query"],
               "expected": sorted(expected)}
        for name, ranked in (("lexical", lexical), ("vector", vector),
                             ("hybrid", hybrid)):
            top = ranked[:k]
            hit = bool(expected & set(top))
            rank = next((i + 1 for i, d in enumerate(ranked) if d in expected), None)
            modes[name].append((hit, rank))
            row[name] = {"hit": hit, "rank": rank, "top": top}
        detail.append(row)

    summary = {}
    for name, results in modes.items():
        total = len(results)
        recall = sum(1 for hit, _ in results if hit) / total
        mrr = sum(1.0 / rank for _, rank in results if rank) / total
        summary[name] = {"recall_at_k": round(recall, 3), "mrr": round(mrr, 3)}
    return {"k": k, "questions": len(QUESTIONS), "summary": summary, "detail": detail}


def main() -> None:
    parser = argparse.ArgumentParser(description="Retrieval evaluation")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--backend", default=None)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    embedder = get_embedder(args.backend)
    with psycopg.connect(pg_dsn()) as conn:
        report = evaluate(conn, embedder, args.k)

    print(f"corpus: synthetic lab documentation; embedder: {embedder.name}")
    print(f"questions: {report['questions']}  k: {report['k']}\n")
    print(f"{'mode':10} {'Recall@K':>9} {'MRR':>7}")
    for name, scores in report["summary"].items():
        print(f"{name:10} {scores['recall_at_k']:>9.3f} {scores['mrr']:>7.3f}")

    misses = [r for r in report["detail"] if not r["hybrid"]["hit"]]
    if misses:
        print(f"\nhybrid misses ({len(misses)}):")
        for row in misses:
            print(f"  {row['id']} {row['query']}")
            print(f"     expected {row['expected']}, got {row['hybrid']['top']}")

    if args.verbose:
        print("\nper question (hybrid rank of first expected doc):")
        for row in report["detail"]:
            print(f"  {row['id']} rank={row['hybrid']['rank']}  {row['query']}")


if __name__ == "__main__":
    main()
