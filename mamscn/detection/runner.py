"""The detection pass: read stored metrics, raise incidents.

Runs on its own schedule, off the ingest path. A pass over a window is
idempotent -- re-running it updates the open incident rather than opening a
second one -- so it is safe to run on a timer and safe to re-run by hand while
tuning thresholds.

Order matters: rules first, then baselines, then correlation. Rules are cheap
and explain themselves; the baseline pass only adds what the rules missed.
"""
from __future__ import annotations

import argparse
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from ..pipeline.store import Store
from . import baselines as bl
from .correlate import CorrelationConfig, correlate
from .model import Point, Series, Symptom
from .rules import RuleConfig, evaluate

log = logging.getLogger("mamscn.detection")

# How far back the baseline is trained, beyond the window being judged.
BASELINE_LOOKBACK = timedelta(hours=24)
# An open incident whose symptoms have not recurred for this long is resolved.
RESOLVE_AFTER = timedelta(minutes=30)


def build_series(rows) -> list[Series]:
    grouped: dict[tuple[str, str, str], list[Point]] = defaultdict(list)
    for device_id, metric, interface, observed_at, value, quality in rows:
        grouped[(device_id, metric, interface)].append(
            Point(observed_at, float(value) if value is not None else None, quality)
        )
    return [
        Series(device_id, metric, interface, sorted(points, key=lambda p: p.observed_at))
        for (device_id, metric, interface), points in grouped.items()
    ]


def baseline_symptoms(
    series_list: list[Series], window_start: datetime, config: RuleConfig
) -> list[Symptom]:
    """Train on history before the window, judge the window itself."""
    symptoms: list[Symptom] = []
    for series in series_list:
        if not series.metric.endswith("_per_sec"):
            continue                       # baselines are for rates, not states
        history, current = bl.split_baseline_and_window(series, window_start)
        if not current.points:
            continue
        baseline = bl.compute_baseline(history)
        if baseline is None:
            continue                       # too little history to judge against
        symptoms += bl.detect_deviations(current, baseline, config)
    return symptoms


def run_once(
    store: Store,
    window: timedelta = timedelta(minutes=15),
    now: datetime | None = None,
    rule_config: RuleConfig | None = None,
) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    window_start = now - window
    rule_config = rule_config or RuleConfig()

    rows = store.load_series(window_start - BASELINE_LOOKBACK, now)
    series_list = build_series(rows)
    if not series_list:
        log.info("no data in window; nothing to detect")
        return {"series": 0, "symptoms": 0, "incidents": 0, "new": 0, "resolved": 0}

    # Rules judge only the window; the longer history is baseline material.
    window_series = [
        Series(s.device_id, s.metric, s.interface,
               [p for p in s if p.observed_at >= window_start])
        for s in series_list
    ]
    window_series = [s for s in window_series if s.points]

    link_speeds = store.load_link_speeds(window_start - BASELINE_LOOKBACK)
    symptoms = evaluate(window_series, now, rule_config, link_speeds)
    symptoms += baseline_symptoms(series_list, window_start, rule_config)

    drafts = correlate(symptoms, store.load_links(), CorrelationConfig())

    created = 0
    for draft in drafts:
        incident_id, is_new = store.record_incident(draft)
        store.record_symptoms(incident_id, draft.symptoms)
        created += int(is_new)
        log.info(
            "%s incident %s: %s (%d symptom(s), %s)",
            "opened" if is_new else "updated", incident_id,
            draft.title, len(draft.symptoms), draft.severity,
        )

    resolved = store.resolve_stale_incidents(now - RESOLVE_AFTER)
    store.commit()

    stats = {
        "series": len(window_series),
        "symptoms": len(symptoms),
        "incidents": len(drafts),
        "new": created,
        "resolved": resolved,
    }
    log.info("detection pass: %s", stats)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="MAMSCN detection pass")
    parser.add_argument("--window-minutes", type=int, default=15)
    parser.add_argument("--interval-seconds", type=int, default=0,
                        help="repeat every N seconds; 0 runs a single pass")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    import time

    with Store() as store:
        while True:
            try:
                run_once(store, window=timedelta(minutes=args.window_minutes))
            except Exception:
                store.rollback()
                log.exception("detection pass failed")
            if args.interval_seconds <= 0:
                return
            time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
