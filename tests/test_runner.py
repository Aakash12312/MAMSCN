"""Detection runner wiring, exercised against a fake store.

Proves the pass joins up -- rows in, incidents out -- without needing
PostgreSQL. The SQL itself is not covered here.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from mamscn.detection.rules import IF_STATUS_DOWN, IF_STATUS_UP, RuleConfig
from mamscn.detection.runner import build_series, run_once

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
CFG = RuleConfig(min_duration=timedelta(seconds=30), min_samples=3)


class FakeStore:
    """Captures what the runner would have written."""

    def __init__(self, rows, links=None, speeds=None):
        self._rows = rows
        self._links = links or {}
        self._speeds = speeds or {}
        self.incidents: list = []
        self.symptoms: dict[str, list] = {}
        self.committed = False
        self.resolved_before = None

    def load_series(self, start, end, device_id=None):
        return [r for r in self._rows if start <= r[3] < end]

    def load_links(self):
        return self._links

    def load_link_speeds(self, start):
        return self._speeds

    def record_incident(self, draft):
        for index, existing in enumerate(self.incidents):
            if existing.fingerprint == draft.fingerprint:
                self.incidents[index] = draft
                return f"incident-{index}", False
        self.incidents.append(draft)
        return f"incident-{len(self.incidents) - 1}", True

    def record_symptoms(self, incident_id, symptoms):
        self.symptoms.setdefault(incident_id, []).extend(symptoms)
        return len(symptoms)

    def resolve_stale_incidents(self, older_than):
        self.resolved_before = older_than
        return 0

    def commit(self):
        self.committed = True


def rows_for(metric, values, device="switch-01", interface="11", step=10, quality="valid"):
    out = []
    for i, value in enumerate(values):
        at = NOW - timedelta(seconds=(len(values) - i) * step)
        out.append((device, metric, interface, at, value, quality))
    return out


def test_runner_turns_rows_into_an_incident():
    store = FakeStore(rows_for("interface.oper_status", [IF_STATUS_DOWN] * 8))
    stats = run_once(store, window=timedelta(minutes=15), now=NOW, rule_config=CFG)

    assert stats["incidents"] == 1
    assert stats["new"] == 1
    assert store.committed
    assert "Interface down" in store.incidents[0].title
    assert store.symptoms["incident-0"]


def test_second_pass_updates_rather_than_duplicates():
    store = FakeStore(rows_for("interface.oper_status", [IF_STATUS_DOWN] * 8))
    run_once(store, window=timedelta(minutes=15), now=NOW, rule_config=CFG)
    stats = run_once(store, window=timedelta(minutes=15), now=NOW, rule_config=CFG)

    assert len(store.incidents) == 1
    assert stats["new"] == 0


def test_healthy_data_raises_nothing():
    store = FakeStore(rows_for("interface.oper_status", [IF_STATUS_UP] * 8))
    stats = run_once(store, window=timedelta(minutes=15), now=NOW, rule_config=CFG)
    assert stats["incidents"] == 0
    assert store.incidents == []


def test_empty_window_is_not_an_error():
    stats = run_once(FakeStore([]), window=timedelta(minutes=15), now=NOW, rule_config=CFG)
    assert stats == {"series": 0, "symptoms": 0, "incidents": 0, "new": 0, "resolved": 0}


def test_history_outside_the_window_is_not_judged_by_rules():
    # An outage that ended two hours ago is baseline material, not a new incident.
    old = [
        ("switch-01", "interface.oper_status", "11",
         NOW - timedelta(hours=2) + timedelta(seconds=i * 10), IF_STATUS_DOWN, "valid")
        for i in range(8)
    ]
    store = FakeStore(old)
    stats = run_once(store, window=timedelta(minutes=15), now=NOW, rule_config=CFG)
    assert stats["incidents"] == 0


def test_build_series_groups_and_orders_points():
    rows = [
        ("d1", "m", "1", NOW, 2.0, "valid"),
        ("d1", "m", "1", NOW - timedelta(seconds=10), 1.0, "valid"),
        ("d1", "m", "2", NOW, 9.0, "valid"),
    ]
    built = {s.key: s for s in build_series(rows)}
    assert set(built) == {("d1", "m", "1"), ("d1", "m", "2")}
    assert [p.value for p in built[("d1", "m", "1")]] == [1.0, 2.0]


def test_link_down_and_errors_on_one_device_report_as_one_incident():
    rows = (
        rows_for("interface.oper_status", [IF_STATUS_DOWN] * 8)
        + rows_for("interface.in_errors_per_sec", [25.0] * 8)
    )
    store = FakeStore(rows)
    stats = run_once(store, window=timedelta(minutes=15), now=NOW, rule_config=CFG)
    assert stats["symptoms"] == 2
    assert stats["incidents"] == 1          # one fault, one incident
