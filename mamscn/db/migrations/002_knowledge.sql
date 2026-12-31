-- Phase 3: the knowledge base behind retrieval.
--
-- Applied after 001_init.sql. Requires pgvector; without it the vector column
-- cannot exist, so this migration is skipped rather than half-applied, and
-- retrieval falls back to lexical search alone.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
        RAISE WARNING 'pgvector missing: skipping 002_knowledge.sql entirely';
        RETURN;
    END IF;

    -- ------------------------------------------------------------ documents
    CREATE TABLE IF NOT EXISTS documents (
        doc_id        TEXT PRIMARY KEY,
        title         TEXT NOT NULL,
        kind          TEXT NOT NULL DEFAULT 'runbook',  -- runbook | incident
        device_type   TEXT NOT NULL DEFAULT 'generic',
        vendor        TEXT NOT NULL DEFAULT 'any',
        scope         TEXT NOT NULL DEFAULT 'lab',
        -- 'synthetic' marks a document that is NOT approved procedure.
        -- Retrieval can filter on it; a report should say when it relied on one.
        status        TEXT NOT NULL DEFAULT 'synthetic',
        revision      INTEGER NOT NULL DEFAULT 1,
        source_path   TEXT NOT NULL,
        -- Detects an unchanged file on re-ingest, so re-running is cheap.
        content_hash  TEXT NOT NULL,
        detectors     TEXT[] NOT NULL DEFAULT '{}',
        attributes    JSONB  NOT NULL DEFAULT '{}'::jsonb,
        ingested_at   TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    -- --------------------------------------------------------------- chunks
    -- One row per document section. Chunking on headings keeps "Checks"
    -- retrievable separately from "Likely causes", which is the whole point:
    -- the agent usually wants one of them, not the page.
    CREATE TABLE IF NOT EXISTS doc_chunks (
        chunk_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        doc_id       TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
        ordinal      INTEGER NOT NULL,
        heading      TEXT,
        -- Full heading path, e.g. 'Elevated interface errors > Checks'.
        heading_path TEXT,
        content      TEXT NOT NULL,
        token_estimate INTEGER NOT NULL DEFAULT 0,
        embedding    vector(384),
        -- Generated, so lexical search can never drift from the text.
        tsv          tsvector GENERATED ALWAYS AS (
                         to_tsvector('english', coalesce(heading, '') || ' ' || content)
                     ) STORED,
        UNIQUE (doc_id, ordinal)
    );

    CREATE INDEX IF NOT EXISTS doc_chunks_tsv_idx ON doc_chunks USING GIN (tsv);
    CREATE INDEX IF NOT EXISTS doc_chunks_doc_idx ON doc_chunks (doc_id);
END
$$;

-- No ivfflat index here, on purpose.
--
-- An approximate index built over a few dozen rows *lowers* recall -- pgvector
-- says so itself when you try ("ivfflat index created with little data ...
-- This will cause low recall"). At this corpus size an exact scan is both
-- faster and correct.
--
-- Once the corpus is large enough to need one (thousands of chunks), create it
-- then, with lists tuned to the row count:
--
--   CREATE INDEX doc_chunks_embedding_idx ON doc_chunks
--       USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100);
--
-- Re-create it after a bulk re-embed: ivfflat centroids are built from the
-- data present at creation time and do not adapt.

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_tables WHERE tablename = 'doc_chunks') THEN
        GRANT SELECT ON documents, doc_chunks TO mamscn_ro;
    END IF;
END
$$;
