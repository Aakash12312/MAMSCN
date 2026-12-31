"""Knowledge ingest and retrieval against a real PostgreSQL + pgvector.

Skipped unless MAMSCN_TEST_DSN is set. Uses its own doc_ids and cleans up.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

from mamscn.knowledge.chunk import chunk_document
from mamscn.knowledge.documents import load_document
from mamscn.knowledge.embed import HashingEmbedder
from mamscn.knowledge.index import KnowledgeIndex
from mamscn.knowledge.search import Filters, search

DSN = os.getenv("MAMSCN_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="set MAMSCN_TEST_DSN to run")

CORPUS = Path(__file__).resolve().parents[1] / "knowledge"
TEST_IDS = {"t-errors", "t-saturation"}

DOC_A = """---
doc_id: t-errors
title: Test elevated interface errors
kind: runbook
device_type: generic
status: synthetic
detectors: [error_rate]
---

# Test elevated interface errors

## Symptoms

Interface error counters climbing steadily on a single access port while
neighbouring ports stay clean and quiet.

## Checks

Compare the error ratio against total packets, and confirm the configured
speed matches the peer on both ends of the link.
"""

DOC_B = """---
doc_id: t-saturation
title: Test link saturation
kind: incident
device_type: cisco-ios
vendor: cisco
status: approved
detectors: [high_utilization]
---

# Test link saturation

## Observed

Throughput pinned at the configured ceiling of the uplink for twenty minutes
with queue drops climbing alongside it.
"""


@pytest.fixture()
def index(tmp_path):
    idx = KnowledgeIndex(DSN, embedder=HashingEmbedder())
    try:
        for name, text in (("a.md", DOC_A), ("b.md", DOC_B)):
            path = tmp_path / name
            path.write_text(text, encoding="utf-8")
            doc = load_document(path)
            idx.upsert_document(doc, chunk_document(doc))
        idx.commit()
        yield idx
    finally:
        with idx.cursor() as cur:
            cur.execute("DELETE FROM documents WHERE doc_id = ANY(%s)",
                        (list(TEST_IDS),))
        idx.commit()
        idx.close()


def test_documents_and_chunks_are_written(index):
    with index.cursor() as cur:
        cur.execute("SELECT count(*) FROM documents WHERE doc_id = ANY(%s)",
                    (list(TEST_IDS),))
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT count(*) FROM doc_chunks WHERE doc_id = ANY(%s)",
                    (list(TEST_IDS),))
        assert cur.fetchone()[0] >= 3


def test_embeddings_are_stored(index):
    with index.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM doc_chunks "
            "WHERE doc_id = ANY(%s) AND embedding IS NULL", (list(TEST_IDS),)
        )
        assert cur.fetchone()[0] == 0


def test_tsvector_is_generated_by_the_database(index):
    with index.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM doc_chunks "
            "WHERE doc_id = %s AND tsv @@ to_tsquery('english', 'error')",
            ("t-errors",),
        )
        assert cur.fetchone()[0] >= 1


def test_reingest_is_skipped_when_content_is_unchanged(index, tmp_path):
    path = tmp_path / "a.md"
    path.write_text(DOC_A, encoding="utf-8")
    assert index.ingest(load_document(path)) == 0


def test_edit_replaces_chunks_rather_than_accumulating(index, tmp_path):
    path = tmp_path / "a.md"
    path.write_text(DOC_A.replace("quiet.", "quiet and unremarkable."), encoding="utf-8")
    index.ingest(load_document(path))
    index.commit()
    with index.cursor() as cur:
        cur.execute("SELECT count(*), count(DISTINCT ordinal) FROM doc_chunks "
                    "WHERE doc_id = %s", ("t-errors",))
        total, distinct = cur.fetchone()
    assert total == distinct          # no duplicated ordinals left behind


def test_cascade_delete_removes_chunks(index):
    with index.cursor() as cur:
        cur.execute("DELETE FROM documents WHERE doc_id = %s", ("t-errors",))
        cur.execute("SELECT count(*) FROM doc_chunks WHERE doc_id = %s", ("t-errors",))
        assert cur.fetchone()[0] == 0
    index.rollback()


# ------------------------------------------------------------------ search
def test_search_finds_the_relevant_document(index):
    hits = search(index._conn, "interface errors climbing on an access port",
                  HashingEmbedder(), limit=10)
    assert "t-errors" in {h.doc_id for h in hits}


def test_search_returns_a_citation_naming_document_and_section(index):
    hits = search(index._conn, "compare the error ratio against total packets",
                  HashingEmbedder(), limit=5)
    citation = hits[0].citation()
    assert "::" in citation
    assert hits[0].heading_path


def test_synthetic_status_is_visible_in_the_citation(index):
    hits = [h for h in search(index._conn, "interface errors climbing",
                              HashingEmbedder(), limit=10)
            if h.doc_id == "t-errors"]
    assert "[synthetic]" in hits[0].citation()


def test_filters_are_applied_before_ranking(index):
    hits = search(index._conn, "uplink throughput ceiling queue drops",
                  HashingEmbedder(), filters=Filters(kind="incident"), limit=10)
    assert hits
    assert all(h.kind == "incident" for h in hits)
    assert "t-errors" not in {h.doc_id for h in hits}


def test_status_filter_excludes_unapproved_documents(index):
    hits = search(index._conn, "interface errors climbing on an access port",
                  HashingEmbedder(), filters=Filters(status="approved"), limit=10)
    assert "t-errors" not in {h.doc_id for h in hits}


def test_detector_filter_selects_by_tag(index):
    """The real corpus shares this database, so assert the property, not the set."""
    hits = search(index._conn, "throughput ceiling", HashingEmbedder(),
                  filters=Filters(detectors=["high_utilization"]), limit=10)
    assert "t-saturation" in {h.doc_id for h in hits}
    assert "t-errors" not in {h.doc_id for h in hits}
    with index.cursor() as cur:
        cur.execute(
            "SELECT bool_and('high_utilization' = ANY(detectors)) FROM documents "
            "WHERE doc_id = ANY(%s)", ([h.doc_id for h in hits],)
        )
        assert cur.fetchone()[0] is True


def test_generic_documents_match_a_specific_device_type(index):
    hits = search(index._conn, "interface errors climbing", HashingEmbedder(),
                  filters=Filters(device_type="juniper-junos"), limit=10)
    # t-errors is device_type 'generic', so it applies to a Juniper box too.
    assert "t-errors" in {h.doc_id for h in hits}


def test_empty_query_returns_nothing(index):
    assert search(index._conn, "   ", HashingEmbedder()) == []
