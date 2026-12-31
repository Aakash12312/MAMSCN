-- Phase 4: what an investigation did, and what it concluded.
--
-- Steps are written as they happen, so a run that crashes or is cancelled
-- leaves a trail. The spend columns are the raw material for the
-- cost-per-investigation measurement in the evaluation plan.

CREATE TABLE IF NOT EXISTS investigations (
    investigation_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    incident_id      UUID REFERENCES incidents(incident_id) ON DELETE CASCADE,
    model            TEXT        NOT NULL,
    outcome          TEXT        NOT NULL DEFAULT 'inconclusive',
    stopped_because  TEXT,
    likely_cause     TEXT,
    confidence       TEXT,
    reasoning        TEXT,
    report           JSONB       NOT NULL DEFAULT '{}'::jsonb,
    -- Citations the model made up. Tracked as a first-class quality metric:
    -- it is the number that says whether the output can be trusted.
    hallucinated_refs TEXT[]     NOT NULL DEFAULT '{}',
    tool_calls       INTEGER     NOT NULL DEFAULT 0,
    tool_errors      INTEGER     NOT NULL DEFAULT 0,
    input_tokens     INTEGER     NOT NULL DEFAULT 0,
    output_tokens    INTEGER     NOT NULL DEFAULT 0,
    duration_seconds NUMERIC(10,2),
    started_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at      TIMESTAMPTZ,
    CONSTRAINT investigations_outcome_ck CHECK (
        outcome IN ('concluded','inconclusive','budget_exhausted','failed','running')
    )
);
CREATE INDEX IF NOT EXISTS investigations_incident_idx
    ON investigations (incident_id, started_at DESC);

CREATE TABLE IF NOT EXISTS investigation_steps (
    step_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    investigation_id UUID NOT NULL REFERENCES investigations(investigation_id)
                     ON DELETE CASCADE,
    ordinal          INTEGER     NOT NULL,
    phase            TEXT        NOT NULL,
    action           TEXT        NOT NULL,
    detail           JSONB       NOT NULL DEFAULT '{}'::jsonb,
    recorded_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (investigation_id, ordinal)
);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mamscn_ro') THEN
        GRANT SELECT ON investigations, investigation_steps TO mamscn_ro;
    END IF;
END
$$;
