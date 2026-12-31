# MAMSCN

Multi-agent monitoring for computer networks, being extended into **NetSage**:
an AI-assisted network investigation platform. Monitoring and detection stay
independent of the language model; AI runs only for selected incidents or
explicit operator questions.

## Status

| NetSage phase | State |
|---|---|
| 1. Monitoring foundation | in progress — collector, normalization and storage rebuilt |
| 2. Detection engine | in progress — rules, baselines, correlation, incidents |
| 3. Knowledge RAG | not started — pgvector tables reserved in the schema |
| 4. Agentic workflow | not started — read-only role reserved in the schema |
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
  detection/    rules.py               sustained threshold rules
                baselines.py           rolling median/MAD baselines
                correlate.py           symptoms -> deduplicated incidents
                runner.py              the detection pass
                model.py               Series / Symptom / IncidentDraft
     ml/        train_*.py             Isolation Forest + classifier training
  db/migrations/001_init.sql           schema, hypertable, read-only role
tests/          unit tests (no Kafka or database needed)
eval/           labeled-scenario evaluation (phase 5)
```

`legacy_snmp_producer.py` and `legacy_consumer.py` are the original scripts,
kept for reference until the new path is validated against them.

## Running it

```bash
cp .env.example .env            # then edit; .env is gitignored
docker compose up -d            # kafka, postgres (timescale+pgvector), grafana, snmpsim
pip install -r requirements.txt

python -m mamscn.collectors.snmp_poller      # --once for a single round
python -m mamscn.pipeline.consumer           # separate terminal
python -m mamscn.detection.runner            # one pass; --interval-seconds 60 to loop
pytest -q
```

The schema in `mamscn/db/migrations/` is applied on the Postgres container's
first start. To reapply it, remove the `pg_data` volume.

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

## Credentials

No credential is hardcoded. Everything is read from `.env` via
`mamscn/config.py`. The schema creates a `mamscn_ro` read-only role for the
phase-4 agent tool API; the model never receives database credentials.

## Reference

Amwayi Harrison and Abraham Mutua, "A Multi-Agent Monitoring System for
Computer Networks," *International Journal of Computer and Organization
Trends* 15, no. 1 (2025): 33–40. DOI: 10.14445/22492593/IJCOT-V15I1P304.
