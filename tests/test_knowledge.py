"""Document parsing, chunking and embedding. No database."""
from __future__ import annotations

from pathlib import Path

import pytest

from mamscn.knowledge.chunk import MIN_CHUNK_CHARS, chunk_document
from mamscn.knowledge.documents import (
    discover,
    load_document,
    parse_frontmatter,
    redact,
)
from mamscn.knowledge.embed import HashingEmbedder, get_embedder
from mamscn.knowledge.search import Filters, to_or_query

CORPUS = Path(__file__).resolve().parents[1] / "knowledge"


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# ------------------------------------------------------------- frontmatter
def test_frontmatter_is_parsed_and_stripped():
    meta, body = parse_frontmatter(
        "---\ndoc_id: rb-x\nrevision: 3\ndetectors: [a, b]\n---\n# Title\n\ntext\n"
    )
    assert meta["doc_id"] == "rb-x"
    assert meta["revision"] == 3
    assert meta["detectors"] == ["a", "b"]
    assert body.startswith("# Title")


def test_document_without_frontmatter_still_loads(tmp_path):
    doc = load_document(write(tmp_path, "some-note.md", "# Heading\n\nbody text\n"))
    assert doc.doc_id == "some-note"
    assert doc.status == "synthetic"        # not approved unless it says so


def test_kind_is_inferred_from_the_incidents_directory(tmp_path):
    folder = tmp_path / "incidents"
    folder.mkdir()
    doc = load_document(write(folder, "inc-1.md", "# x\n\nbody of the incident\n"))
    assert doc.kind == "incident"


# ---------------------------------------------------------------- redaction
@pytest.mark.parametrize("line", [
    "community: s3cr3t-string",
    "SNMP community = publicprivate123",
    "password: hunter2",
    "api_key: abcd1234",
])
def test_credentials_are_redacted(line):
    assert "[REDACTED]" in redact(line)
    assert "hunter2" not in redact(line)


def test_redaction_happens_before_hashing(tmp_path):
    a = load_document(write(tmp_path, "a.md", "# T\n\npassword: one\n\nmore body here\n"))
    b = load_document(write(tmp_path, "b.md", "# T\n\npassword: two\n\nmore body here\n"))
    # Both redact to the same text, so neither secret reaches the index.
    assert "[REDACTED]" in a.body and "[REDACTED]" in b.body
    assert "one" not in a.body and "two" not in b.body


def test_content_hash_changes_with_content(tmp_path):
    a = load_document(write(tmp_path, "a.md", "# T\n\n" + "x" * 200))
    b = load_document(write(tmp_path, "b.md", "# T\n\n" + "y" * 200))
    assert a.content_hash != b.content_hash


# ----------------------------------------------------------------- chunking
def test_chunks_split_on_headings():
    doc = load_document(CORPUS / "runbooks" / "interface-errors.md")
    headings = [c.heading for c in chunk_document(doc)]
    assert headings == ["Symptoms", "Likely causes", "Checks", "Do not"]


def test_chunk_carries_a_citable_heading_path():
    doc = load_document(CORPUS / "runbooks" / "interface-errors.md")
    checks = [c for c in chunk_document(doc) if c.heading == "Checks"][0]
    assert checks.heading_path == "Elevated interface errors > Checks"


def test_sections_are_not_split_mid_section():
    doc = load_document(CORPUS / "runbooks" / "interface-errors.md")
    checks = [c for c in chunk_document(doc) if c.heading == "Checks"][0]
    # The whole checklist travels together, or retrieval returns half of it.
    assert "error ratio" in checks.content
    assert "inbound only or both directions" in checks.content


def test_tiny_section_is_folded_into_the_next(tmp_path):
    doc = load_document(write(
        tmp_path, "t.md",
        "# Title\n\n## Tiny\n\nshort\n\n## Real\n\n" + "a long body. " * 20,
    ))
    chunks = chunk_document(doc)
    assert all(len(c.content) >= MIN_CHUNK_CHARS for c in chunks)
    assert "short" in chunks[0].content


def test_ordinals_are_contiguous():
    doc = load_document(CORPUS / "incidents" / "inc-2026-014-uplink-errors.md")
    chunks = chunk_document(doc)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_every_corpus_document_produces_chunks():
    for path in discover(CORPUS):
        doc = load_document(path)
        assert chunk_document(doc), f"{path} produced no chunks"


def test_corpus_is_labelled_synthetic():
    # Nothing here should be presented as approved procedure.
    for path in discover(CORPUS):
        assert load_document(path).status == "synthetic"


# ---------------------------------------------------------------- embedding
def test_hashing_embedder_is_deterministic():
    e = HashingEmbedder()
    assert e.encode(["interface errors"]) == e.encode(["interface errors"])


def test_embeddings_are_unit_length():
    vector = HashingEmbedder().encode(["some network text about discards"])[0]
    assert sum(v * v for v in vector) == pytest.approx(1.0, abs=1e-9)


def test_embedding_dimension_matches_the_schema():
    assert HashingEmbedder().dim == 384


def test_empty_text_does_not_crash():
    assert len(HashingEmbedder().encode([""])[0]) == 384


def test_unknown_backend_is_rejected():
    with pytest.raises(ValueError):
        get_embedder("not-a-backend")


# ------------------------------------------------------------ query building
def test_or_query_keeps_every_term():
    assert to_or_query("errors on uplink") == "errors | on | uplink"


def test_or_query_drops_tsquery_operators():
    # Anything that is not alphanumeric, '_' or '.' never reaches to_tsquery.
    built = to_or_query("errors & (uplink | !down)")
    assert "&" not in built and "!" not in built and "(" not in built


def test_or_query_of_punctuation_only_is_none():
    assert to_or_query("?? !!") is None


def test_filters_treat_generic_documents_as_applying_everywhere():
    params: list = []
    sql = Filters(device_type="cisco-ios").sql(params)
    assert "generic" in sql
    assert params == ["cisco-ios"]


def test_filters_with_nothing_set_add_no_sql():
    params: list = []
    assert Filters().sql(params) == ""
    assert params == []
