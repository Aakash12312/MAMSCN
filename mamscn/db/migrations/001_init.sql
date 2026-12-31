-- MAMSCN / NetSage phase 1-2 schema.
-- Loaded automatically by the postgres container on first start.

-- Extensions are optional so the schema also applies to a plain PostgreSQL:
-- TimescaleDB only makes `metrics` a hypertable (a storage optimization), and
-- pgvector is not used until phase 3. Missing either is a warning, not a
-- failed migration, which keeps a developer unblocked on a stock image.
CREATE EXTENSION IF NOT EXISTS pgcrypto;

DO $$
BEGIN
    CREATE EXTENSION IF NOT EXISTS timescaledb;
EXCEPTION WHEN OTHERS THEN
    RAISE WARNING 'timescaledb unavailable (%); metrics stays a plain table', SQLERRM;
END
$$;

DO $$
BEGIN
    CREATE EXTENSION IF NOT EXISTS vector;
EXCEPTION WHEN OTHERS THEN
    RAISE WARNING 'pgvector unavailable (%); phase-3 RAG will need it', SQLERRM;
END
$$;

-- ---------------------------------------------------------------- inventory
CREATE TABLE IF NOT EXISTS devices (
    device_id     TEXT PRIMARY KEY,
    hostname      TEXT NOT NULL,
    address       TEXT NOT NULL,
    device_type   TEXT NOT NULL DEFAULT 'generic',
    site          TEXT,
    snmp_version  TEXT NOT NULL DEFAULT 'v2c',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Topology, so the agent can answer get_neighbors(device).
CREATE TABLE IF NOT EXISTS device_links (
    device_id        TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    local_interface  TEXT,
    neighbor_id      TEXT NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    remote_interface TEXT,
    PRIMARY KEY (device_id, local_interface, neighbor_id, remote_interface)
);

-- ------------------------------------------------------------------ metrics
-- One row per normalized observation. The raw OID and raw value are kept so a
-- reported cause can always be traced back to what the device actually said.
CREATE TABLE IF NOT EXISTS metrics (
    event_id      UUID        NOT NULL DEFAULT gen_random_uuid(),
    device_id     TEXT        NOT NULL,
    observed_at   TIMESTAMPTZ NOT NULL,
    metric        TEXT        NOT NULL,          -- e.g. interface.in_errors_per_sec
    interface     TEXT        NOT NULL DEFAULT '-',
    value         DOUBLE PRECISION,              -- NULL when quality <> 'valid'
    unit          TEXT,
    quality       TEXT        NOT NULL DEFAULT 'valid',
    source        TEXT        NOT NULL DEFAULT 'snmp',
    raw_oid       TEXT,
    raw_value     TEXT,
    collector     TEXT,
    ingested_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT metrics_quality_ck CHECK (
        quality IN ('valid','unavailable','reset','rollover','suspect','first_sample')
    ),
    -- Idempotent ingest: a Kafka replay cannot duplicate an observation.
    PRIMARY KEY (device_id, observed_at, metric, interface)
);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'timescaledb') THEN
        PERFORM create_hypertable('metrics', 'observed_at', if_not_exists => TRUE);
    END IF;
END
$$;
CREATE INDEX IF NOT EXISTS metrics_lookup_idx
    ON metrics (device_id, metric, observed_at DESC);
CREATE INDEX IF NOT EXISTS metrics_quality_idx
    ON metrics (quality, observed_at DESC) WHERE quality <> 'valid';

-- ------------------------------------------------------------------- events
-- Discrete events: syslog lines, poll failures, link transitions.
CREATE TABLE IF NOT EXISTS events (
    event_id    UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id   TEXT        NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    source      TEXT        NOT NULL,            -- snmp | syslog | probe
    severity    TEXT        NOT NULL DEFAULT 'info',
    kind        TEXT        NOT NULL,
    message     TEXT,
    attributes  JSONB       NOT NULL DEFAULT '{}'::jsonb,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS events_lookup_idx
    ON events (device_id, observed_at DESC);

-- ----------------------------------------------------------------- baselines
CREATE TABLE IF NOT EXISTS baselines (
    device_id   TEXT NOT NULL,
    metric      TEXT NOT NULL,
    interface   TEXT NOT NULL DEFAULT '-',
    -- 'window' alone is a reserved word in PostgreSQL (the window-function
    -- clause), so the column carries the suffix.
    window_span TEXT NOT NULL,                   -- e.g. '1h', '24h'
    median      DOUBLE PRECISION,
    mad         DOUBLE PRECISION,                -- median absolute deviation
    sample_count INTEGER NOT NULL DEFAULT 0,
    computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, metric, interface, window_span)
);

-- ----------------------------------------------------------------- incidents
CREATE TABLE IF NOT EXISTS incidents (
    incident_id   UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id     TEXT        NOT NULL,
    title         TEXT        NOT NULL,
    severity      TEXT        NOT NULL DEFAULT 'warning',
    status        TEXT        NOT NULL DEFAULT 'open',
    fingerprint   TEXT        NOT NULL,          -- dedup key while open
    opened_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at     TIMESTAMPTZ,
    investigated  BOOLEAN     NOT NULL DEFAULT FALSE,
    CONSTRAINT incidents_status_ck CHECK (status IN ('open','resolved','suppressed'))
);
-- At most one open incident per fingerprint: this is the dedup guarantee.
CREATE UNIQUE INDEX IF NOT EXISTS incidents_open_fingerprint_idx
    ON incidents (fingerprint) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS symptoms (
    symptom_id   UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    incident_id  UUID        REFERENCES incidents(incident_id) ON DELETE SET NULL,
    device_id    TEXT        NOT NULL,
    detector     TEXT        NOT NULL,           -- rule name or 'baseline'
    metric       TEXT,
    interface    TEXT        NOT NULL DEFAULT '-',
    severity     TEXT        NOT NULL DEFAULT 'warning',
    summary      TEXT        NOT NULL,
    started_at   TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL,
    details      JSONB       NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS symptoms_incident_idx ON symptoms (incident_id);

-- Every claim an investigation makes points at a row here.
CREATE TABLE IF NOT EXISTS incident_evidence (
    evidence_id  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    incident_id  UUID        NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    kind         TEXT        NOT NULL,           -- metric | event | document | query
    reference    TEXT        NOT NULL,           -- event_id, doc id, or the query run
    note         TEXT,
    recorded_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- -------------------------------------------------------- read-only role
-- The agent tool API connects as this role; it never gets write credentials.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mamscn_ro') THEN
        CREATE ROLE mamscn_ro LOGIN PASSWORD 'change-me-too';
    END IF;
END
$$;
-- Enforced on the role, so every session it opens is read-only regardless
-- of what the client remembers to set.
ALTER ROLE mamscn_ro SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE mamscn TO mamscn_ro;
GRANT USAGE ON SCHEMA public TO mamscn_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO mamscn_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO mamscn_ro;
