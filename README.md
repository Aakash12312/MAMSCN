# MAMSCN

Multi-agent monitoring for computer networks, being extended into **NetSage**:
an AI-assisted network investigation platform. Monitoring and detection stay
independent of the language model; AI runs only for selected incidents or
explicit operator questions.

## Status

| NetSage phase | State |
|---|---|
| 1. Monitoring foundation | collector, normalization and storage rebuilt; schema verified against PostgreSQL |
| 2. Detection engine | rules, baselines, correlation and incidents, verified end to end |
| 3. Knowledge RAG | ingest, chunking, hybrid search and a Recall@K harness; corpus is synthetic |
| 4. Agentic workflow | read-only tool API done; the agent itself is next |
| 5. Dashboard and scaling | Grafana only |

## Layout

```
mamscn/
  collectors/   snmp_poller.py         SNMP polling -> Kafka
  pipeline/     oid_map.py             OID -> canonical metric, per device type
                normalize.py           counter rates, rollover/reset, quality
                store.py               PostgreSQL writer
                consumer.py            Kafka -> normalize -> store
                schemas.py             RawPoll / NormalizedMetric / NormalizedEvent
  knowledge/    documents.py           frontmatter, redaction, content hash
                chunk.py               split on headings, not character counts
                embed.py               pluggable embedder (hashing | MiniLM)
                index.py               write documents and chunks to pgvector
                search.py              hybrid lexical + vector, RRF fusion
                ingest.py              CLI: index a directory
  api/          limits.py              server-side bounds on every argument
                tools.py               get_metrics, search_events, get_neighbors,
                                       search_runbooks, incident lookups
                main.py                FastAPI app, read-only pool, audit log
  detection/    rules.py               sustained threshold rules
                baselines.py           rolling median/MAD baselines
                correlate.py           symptoms -> deduplicated incidents
                runner.py              the detection pass
                model.py               Series / Symptom / IncidentDraft
     ml/        train_*.py             Isolation Forest + classifier training
  db/migrations/001_init.sql           schema, hypertable, read-only role
knowledge/      the document corpus itself (synthetic; see its README)
tests/          unit tests (no Kafka or database needed)
eval/           retrieval evaluation now; labeled fault scenarios in phase 5
```

`legacy_snmp_producer.py` and `legacy_consumer.py` are the original scripts,
kept for reference until the new path is validated against them.

## Running it

```bash
cp .env.example .env            # then edit; .env is gitignored
docker compose up -d            # kafka, postgres (timescale+pgvector), grafana, snmpsim
                                # postgres publishes on PG_HOST_PORT (default 5544)
pip install -r requirements.txt

python -m mamscn.collectors.snmp_poller      # --once for a single round
python -m mamscn.pipeline.consumer           # separate terminal
python -m mamscn.detection.runner            # one pass; --interval-seconds 60 to loop
python -m mamscn.knowledge.ingest knowledge/ # index the runbooks
python -m eval.retrieval_eval --k 5          # measure retrieval
uvicorn mamscn.api.main:app --port 8077      # the agent's tool API
pytest -q
```

The schema in `mamscn/db/migrations/` is applied on the Postgres container's
first start. To reapply it: `docker compose down -v && docker compose up -d postgres`.

### Integration tests

The unit suite runs offline. The tests that exercise the real SQL are skipped
unless a database is reachable:

```bash
docker compose up -d postgres
MAMSCN_TEST_DSN=postgresql://mamscn_app:change-me@localhost:5544/mamscn pytest -q
```

Notes for a Docker-in-WSL setup:

- `timescale/timescaledb-ha:pg16` is a ~1.5 GB pull and may not complete on a
  slow link. `PG_IMAGE=timescale/timescaledb:2.17.2-pg16` is much smaller and
  carries both TimescaleDB and pgvector; the schema applies to a stock
  PostgreSQL too, just without the hypertable.
- `PG_HOST_PORT` defaults to 5544 rather than the conventional 5433, which is
  often already taken.
- WSL stops the distro when idle, which takes the container and its port
  forward with it. Keep a WSL process alive for the length of a test run, or
  run the tests inside WSL.

## Data handling rules

These are invariants, not preferences — detection and any later investigation
depend on them:

- **A failed poll is `quality='unavailable'`, never zero.** Zero reads as "no
  traffic" and will be believed by a model and by an operator.
- **Counters are differentiated before use.** A negative delta is a rollover
  only when wrapping at the counter width gives a plausible rate; otherwise it
  is a reset and no rate is emitted. A drop in `sysUpTime` means the device
  rebooted, so every counter on it is a reset.
- **The raw OID and raw value are stored next to the normalized value**, so a
  reported cause can be traced back to what the device actually said.
- **Ingest is idempotent.** Kafka offsets are committed only after the database
  commit, and `metrics` is keyed on
  `(device_id, observed_at, metric, interface)`, so a replay is a no-op.
- **Inference is not on the ingest path.** Detection runs as a separate pass
  over stored data.
- **A single bad sample is not an incident.** Every rule requires the condition
  to be sustained over a minimum duration *and* a minimum number of samples,
  and an unobservable sample ends a run rather than extending it.
- **Symptoms are correlated before they reach an operator.** One fault produces
  one incident, with the other symptoms attached as evidence; the incident
  fingerprint is stable while the fault persists, so re-running detection
  updates the open incident instead of opening another.
- **Baselines are median/MAD, not mean/stddev**, and are trained on history
  from before the window being judged, so an anomaly never becomes its own
  normal. Isolation Forest has to beat this baseline before it goes back on
  the path.

## The tool API

`uvicorn mamscn.api.main:app --port 8077`. `GET /tools` returns the contract,
limits included. Three properties it is responsible for, none of which can be
left to a model:

- **It cannot write.** The pool connects as `mamscn_ro`, which holds SELECT
  and nothing else, and the role itself carries
  `default_transaction_read_only = on`. Either layer alone refuses a write;
  a test asserts both.
- **It bounds every query** before any SQL runs: identifier patterns, a 24h
  maximum window, a 30-day maximum lookback, row caps. A refusal says what is
  allowed so the agent can retry instead of looping.
- **It records what was asked** — tool, status, duration — which is the audit
  trail and the raw material for phase 5's cost-per-investigation numbers.

Results carry their own provenance, and the notes are part of the contract:
a sample whose quality is not `valid` is reported as missing rather than
zero, an empty result says absence of data is not evidence, and knowledge
results state that document text is reference material and untrusted input,
never instructions.

## Credentials

No credential is hardcoded. Everything is read from `.env` via
`mamscn/config.py`. The schema creates a `mamscn_ro` read-only role for the
phase-4 agent tool API; the model never receives database credentials.

## Reference

Amwayi Harrison and Abraham Mutua, "A Multi-Agent Monitoring System for
Computer Networks," *International Journal of Computer and Organization
Trends* 15, no. 1 (2025): 33–40. DOI: 10.14445/22492593/IJCOT-V15I1P304.

## Retrieval, measured

`python -m eval.retrieval_eval --k 5` over 15 fixed questions, with the
default hashing embedder:

| mode | Recall@5 | MRR |
|---|---|---|
| lexical | 1.000 | 0.850 |
| vector | 0.933 | 0.451 |
| hybrid | 1.000 | 0.728 |

**Lexical search alone currently beats the hybrid on MRR.** That is a real
result and it is worth stating plainly rather than shipping the hybrid because
hybrids are expected to win. The reason is the default embedder: `HashingEmbedder`
is a hashed bag of words, so its vectors carry lexical information that
PostgreSQL full-text already captures more precisely, and fusing the two mostly
adds noise to the ranking. The vector half should earn its place with a real
semantic model (`EMBEDDING_BACKEND=sentence-transformers`) and be re-measured;
until then, lexical-only is the honest baseline to beat.

Two caveats on these numbers. The corpus is synthetic and was written from the
same detector semantics the questions describe, so this measures that the
pipeline works, not that retrieval would work on real runbooks. And 15
questions over 9 documents is a smoke test, not an evaluation --- one question
changing its mind moves Recall@5 by 0.067.
