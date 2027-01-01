# MAMSCN

Multi-agent SNMP monitoring with anomaly detection and a web dashboard.

## What changed

**The anomaly detector never fired.** The shipped Isolation Forest was fitted
on the whole dataset with `contamination=0.05`, and the consumer compared its
scores against a hardcoded `-0.1`. The lowest score that model can produce is
`-0.0594`, so nothing ever crossed the threshold. The recorded output agrees:
all 442 rows in `snmp_consumed_ai.csv` are labelled `Normal`, with scores
between `-0.0827` and `-0.0814`.

**Isolation Forest was pointed at the wrong distribution.** It isolates points
that are easy to separate, which only means "anomalous" when anomalies are
rare. In `datasets/all_data (3).csv` they are 88% of the rows — 4,398 attacks
against 600 normal. It is now fitted on normal traffic only, as a novelty
detector, and the threshold is chosen on a validation split.

**Grafana is replaced by a React dashboard.** Grafana read the MySQL table
directly, so the anomaly logic lived in panel SQL and the model's own
threshold and metrics were not visible anywhere. The dashboard shows what the
detector found *and* what the detector is.

## Results

Held-out test split, 1,000 rows, 88% attacks:

| method | ROC AUC | precision | recall | F1 | FPR |
|---|---|---|---|---|---|
| original (fit on all, thr −0.1) | 0.706 | 0.000 | 0.000 | 0.000 | 0.000 |
| original (held-out, thr −0.1) | 0.680 | 0.000 | 0.000 | 0.000 | 0.000 |
| **novelty IF (normal-only, tuned)** | **0.984** | **0.997** | **1.000** | **0.998** | **0.025** |
| one-class SVM (normal-only) | 0.985 | 0.985 | 0.998 | 0.992 | 0.108 |
| LOF (normal-only) | 0.975 | 0.995 | 0.995 | 0.995 | 0.033 |
| supervised RF (ceiling) | 1.000 | 1.000 | 1.000 | 1.000 | 0.000 |

The original rows score 0.000 on precision, recall and F1 because they flag
nothing at all. Their ROC AUC is non-zero because ranking is judged without a
threshold — which is exactly why both are reported.

Reproduce: `python -m detection.benchmark`

### Does it generalise past the dataset?

`python -m detection.synthetic_attacks` builds traffic that is in no row of
the dataset: a real normal row plus the additive shift measured between that
attack class and normal, with 25% jitter.

```
mean detection across 7 profiles   99%
control (real normal rows)          7%   (2/30; test-set FPR is 2.5%)
```

Getting that right took three attempts and the failures are instructive. The
first version jittered all 34 features of a median row independently, which
destroys the correlations that make a row normal — 65% of the *controls* were
flagged. The second multiplied the counters each attack moves, and detection
fell to 13%: in this dataset the separating counters are **zero** in normal
traffic (`ifInDiscards11` is 0 and reaches ~4,200 during every attack
capture), and multiplying zero leaves zero, so the synthetic attacks never
carried the signature. Measuring the deltas additively from the data fixed
it.

Two caveats worth carrying into any write-up. The supervised Random Forest is
a ceiling, not a rival: it needs labelled examples of the attacks it will
meet, and the novelty detector does not. And precision looks generous because
only 12% of the test split is normal traffic — read FPR alongside it.

## Running it

```bash
pip install -r requirements.txt

python -m detection.train          # writes models/anomaly_detector.joblib
python -m detection.benchmark      # the table above

cd frontend && npm install && npm run build && cd ..
uvicorn api.main:app --port 8000   # dashboard at http://localhost:8000
python snmp_producer.py --check    # parse inventory, check model coverage
python snmp_producer.py            # poll and publish; needs Kafka
python consumer_writer_snmp.py     # live scoring; needs Kafka + MySQL
```

`DB_PASSWORD` must be set in `.env` or the environment. It used to be
defaulted in the source and is not any more.

For frontend development, run `npm run dev` (port 5173) alongside the API;
Vite proxies `/api` to port 8000.

Without MySQL the API serves the recorded CSV and says so, in `/api/health`
and as a badge in the UI. A dashboard that quietly showed sample data as
though it were live would be worse than one that failed.

## Layout

```
detection/
  data.py        loading, splitting, scaling (fitted on train only)
  anomaly.py     the novelty detector and threshold selection
  classify.py    attack-type classifier, for flagged samples only
  synthetic_attacks.py  generalisation check on traffic outside the dataset
  artifact.py    the saved model: weights, threshold, metrics, versions
  train.py       CLI
  benchmark.py   the comparison table above
api/
  sources.py     MySQL, or the recorded CSV, behind one interface
  main.py        FastAPI; serves the built frontend too
frontend/        React + Vite + Recharts
tests/           37 tests, no MySQL or Kafka needed
```

The threshold travels inside the artifact rather than sitting in the consumer
as a constant, so it cannot drift away from the model that produced the
scores it judges — which is how the original bug survived.

## Known issues

- `models/*.pkl` from the old pipeline cannot be loaded by current
  scikit-learn (pickled under 1.5.1, installed 1.10.0). Retrain rather than
  attempting to load them.
- One dataset column is named `tcp?ActiveOpens`, apparently a corrupted
  header. It is carried through as-is so feature order stays faithful to the
  source.
- The attack-type classifier is supervised, so it can only name the eight
  attack types it was trained on. It sits *behind* the detector for that
  reason: novel traffic is still caught as an anomaly even when its label is
  wrong — visible in the synthetic check above, where detection is 99% but
  several profiles are given the wrong name.
- Grafana is left in `docker-compose.yml`. The dashboard replaces it for
  day-to-day use; removing the service is a separate change.
