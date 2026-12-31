"""Integration tests against a real PostgreSQL.

These are the tests the unit suite cannot be: every query in store.py and the
whole of 001_init.sql only exist as SQL text until something runs them.

Skipped unless MAMSCN_TEST_DSN points at a reachable database, so the default
`pytest` run stays offline. Each test rolls back, so the database is left as
it was found.

    docker compose up -d postgres
    MAMSCN_TEST_DSN=postgresql://mamscn_app:change-me@localhost:5433/mamscn pytest tests/test_store_integration.py
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

psycopg = pytest.importorskip("psycopg")

from mamscn.detection.model import IncidentDraft, Symptom
from mamscn.pipeline.schemas import NormalizedEvent, NormalizedMetric
from mamscn.pipeline.store import Store

DSN = os.getenv("MAMSCN_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="set MAMSCN_TEST_DSN to run")

# Relative to real time: latest_counter_samples() only looks back an hour,
# so a hardcoded date would silently fall outside every seed query.
NOW = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
DEVICE = "it-switch-01"
NEIGHBOUR = "it-router-01"


@pytest.fixture()
def store():
    """A Store whose work is always rolled back."""
    s = Store(DSN)
    try:
        s.upsert_device(DEVICE, DEVICE, "127.0.0.1:11611", "generic")
        s.upsert_device(NEIGHBOUR, NEIGHBOUR, "127.0.0.1:11612", "generic")
        yield s
    finally:
        s.rollback()
        s.close()


def metric(name, value, offset_s=0, quality="valid", interface="11", device=DEVICE):
    return NormalizedMetric(
        device_id=device,
        observed_at=NOW + timedelta(seconds=offset_s),
        metric=name,
        interface=interface,
        value=value,
        unit="octets",
        quality=quality,
        raw_oid="1.3.6.1.2.1.2.2.1.10.11",
        raw_value=str(value),
        collector="test",
    )


# ------------------------------------------------------------------ schema
def test_schema_objects_exist(store):
    with store.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public'"
        )
        tables = {row[0] for row in cur.fetchall()}
    assert {
        "devices", "device_links", "metrics", "events", "baselines",
        "incidents", "symptoms", "incident_evidence",
    } <= tables


def has_extension(store, name: str) -> bool:
    with store.cursor() as cur:
        cur.execute("SELECT count(*) FROM pg_extension WHERE extname = %s", (name,))
        return cur.fetchone()[0] == 1


def test_metrics_is_a_hypertable_when_timescaledb_is_present(store):
    if not has_extension(store, "timescaledb"):
        pytest.skip("timescaledb not installed in this image")
    with store.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM timescaledb_information.hypertables "
            "WHERE hypertable_name = 'metrics'"
        )
        assert cur.fetchone()[0] == 1


def test_pgvector_is_available_for_phase_3(store):
    if not has_extension(store, "vector"):
        pytest.skip("pgvector not installed in this image; phase 3 will need it")
    assert has_extension(store, "vector")


def test_quality_check_constraint_rejects_nonsense(store):
    with pytest.raises(psycopg.errors.CheckViolation):
        store.write([metric("interface.in_octets", 1.0, quality="probably_fine")])
    store.rollback()


# ------------------------------------------------------------------ writes
def test_write_then_read_back(store):
    store.write([metric("interface.in_octets", 1000.0)])
    rows = store.read_metrics(DEVICE, "interface.in_octets",
                              NOW - timedelta(minutes=1), NOW + timedelta(minutes=1))
    assert len(rows) == 1
    assert rows[0][2] == 1000.0
    assert rows[0][5] == "1.3.6.1.2.1.2.2.1.10.11"      # raw OID retained


def test_replay_is_idempotent(store):
    """The whole offset-commit strategy rests on this."""
    row = metric("interface.in_octets", 1000.0)
    store.write([row])
    store.write([row])
    store.write([row])
    rows = store.read_metrics(DEVICE, "interface.in_octets",
                              NOW - timedelta(minutes=1), NOW + timedelta(minutes=1))
    assert len(rows) == 1


def test_unavailable_is_stored_with_a_null_value(store):
    store.write([metric("device.reachable", None, quality="unavailable", interface="-")])
    rows = store.read_metrics(DEVICE, "device.reachable",
                              NOW - timedelta(minutes=1), NOW + timedelta(minutes=1))
    assert rows[0][2] is None
    assert rows[0][4] == "unavailable"


def test_events_accept_jsonb_attributes(store):
    store.write([], [NormalizedEvent(
        device_id=DEVICE, observed_at=NOW, kind="poll.failed", severity="warning",
        message="timeout", attributes={"address": "127.0.0.1:11611", "tries": 3},
    )])
    with store.cursor() as cur:
        cur.execute(
            "SELECT attributes->>'tries', kind FROM events WHERE device_id = %s",
            (DEVICE,),
        )
        assert cur.fetchone() == ("3", "poll.failed")


# ------------------------------------------------------------------- reads
def test_seed_query_excludes_rate_metrics(store):
    store.write([
        metric("interface.in_octets", 1000.0),
        metric("interface.in_octets_per_sec", 42.0),
    ])
    names = {r[1] for r in store.latest_counter_samples() if r[0] == DEVICE}
    assert "interface.in_octets" in names
    assert "interface.in_octets_per_sec" not in names


def test_seed_query_takes_the_most_recent_sample(store):
    store.write([
        metric("interface.in_octets", 1000.0, offset_s=0),
        metric("interface.in_octets", 3000.0, offset_s=20),
        metric("interface.in_octets", 2000.0, offset_s=10),
    ])
    rows = [r for r in store.latest_counter_samples()
            if r[0] == DEVICE and r[1] == "interface.in_octets"]
    assert len(rows) == 1
    assert rows[0][4] == 3000.0


def test_load_series_includes_unavailable_rows(store):
    store.write([
        metric("device.reachable", None, quality="unavailable", interface="-"),
        metric("interface.in_octets", 5.0),
    ])
    rows = store.load_series(NOW - timedelta(minutes=1), NOW + timedelta(minutes=1),
                             device_id=DEVICE)
    qualities = {r[1]: r[5] for r in rows}
    assert qualities["device.reachable"] == "unavailable"


def test_load_links_is_symmetric(store):
    with store.cursor() as cur:
        cur.execute(
            "INSERT INTO device_links (device_id, local_interface, neighbor_id, "
            "remote_interface) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (DEVICE, "11", NEIGHBOUR, "1"),
        )
    links = store.load_links()
    assert NEIGHBOUR in links[DEVICE]
    assert DEVICE in links[NEIGHBOUR]


def test_load_link_speeds(store):
    store.write([metric("interface.speed", 1e9)])
    speeds = store.load_link_speeds(NOW - timedelta(hours=1))
    assert speeds[(DEVICE, "11")] == 1e9


# --------------------------------------------------------------- incidents
def draft(fingerprint=f"{DEVICE}|link_down|interface.oper_status|11", severity="critical"):
    symptom = Symptom(
        device_id=DEVICE, detector="link_down", summary="interface 11 down",
        started_at=NOW, last_seen_at=NOW + timedelta(minutes=1),
        severity=severity, metric="interface.oper_status", interface="11",
        details={"samples": 6},
    )
    return IncidentDraft(device_id=DEVICE, title="Interface down on it-switch-01 11",
                         severity=severity, fingerprint=fingerprint, symptoms=[symptom])


def test_record_incident_reports_insert_versus_update(store):
    """The xmax trick behind the 'new incident?' flag, actually executed."""
    first_id, created = store.record_incident(draft())
    assert created is True

    second_id, created_again = store.record_incident(draft())
    assert created_again is False
    assert second_id == first_id            # deduped onto the open incident


def test_partial_unique_index_allows_a_new_incident_after_resolution(store):
    incident_id, _ = store.record_incident(draft())
    with store.cursor() as cur:
        cur.execute(
            "UPDATE incidents SET status='resolved', closed_at=now() "
            "WHERE incident_id = %s", (incident_id,),
        )
    new_id, created = store.record_incident(draft())
    assert created is True
    assert new_id != incident_id            # the same fault can recur later


def test_record_symptoms_does_not_duplicate_on_a_second_pass(store):
    incident_id, _ = store.record_incident(draft())
    d = draft()
    assert store.record_symptoms(incident_id, d.symptoms) == 1
    assert store.record_symptoms(incident_id, d.symptoms) == 0
    with store.cursor() as cur:
        cur.execute("SELECT count(*) FROM symptoms WHERE incident_id = %s",
                    (incident_id,))
        assert cur.fetchone()[0] == 1


def test_resolve_stale_incidents_closes_only_the_quiet_ones(store):
    store.record_incident(draft())
    assert store.resolve_stale_incidents(NOW - timedelta(hours=1)) == 0
    assert store.resolve_stale_incidents(NOW + timedelta(hours=1)) >= 1


def test_readonly_role_exists_and_cannot_write(store):
    with store.cursor() as cur:
        cur.execute("SELECT count(*) FROM pg_roles WHERE rolname = 'mamscn_ro'")
        assert cur.fetchone()[0] == 1
        cur.execute(
            "SELECT has_table_privilege('mamscn_ro', 'metrics', 'SELECT'), "
            "       has_table_privilege('mamscn_ro', 'metrics', 'INSERT')"
        )
        can_select, can_insert = cur.fetchone()
    assert can_select is True
    assert can_insert is False


# --------------------------------------------------- end-to-end detection
def test_detection_pass_turns_stored_metrics_into_an_incident():
    """The whole phase-2 path against a real database.

    Commits, so it cleans up after itself rather than using the rollback
    fixture.
    """
    from mamscn.detection.rules import IF_STATUS_DOWN, RuleConfig
    from mamscn.detection.runner import run_once

    device = "it-e2e-01"
    store = Store(DSN)
    try:
        store.upsert_device(device, device, "127.0.0.1:11699", "generic")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        store.write([
            NormalizedMetric(
                device_id=device,
                observed_at=now - timedelta(seconds=(8 - i) * 10),
                metric="interface.oper_status",
                interface="11",
                value=IF_STATUS_DOWN,
                unit="state",
                quality="valid",
                collector="test",
            )
            for i in range(8)
        ])
        store.commit()

        stats = run_once(
            store,
            window=timedelta(minutes=15),
            now=now,
            rule_config=RuleConfig(min_duration=timedelta(seconds=30), min_samples=3),
        )
        assert stats["new"] == 1

        with store.cursor() as cur:
            cur.execute(
                "SELECT title, severity, status FROM incidents WHERE device_id = %s",
                (device,),
            )
            title, severity, status = cur.fetchone()
        assert "Interface down" in title
        assert (severity, status) == ("critical", "open")

        # A second pass must not open a duplicate.
        again = run_once(
            store,
            window=timedelta(minutes=15),
            now=now,
            rule_config=RuleConfig(min_duration=timedelta(seconds=30), min_samples=3),
        )
        assert again["new"] == 0
    finally:
        with store.cursor() as cur:
            cur.execute(
                "DELETE FROM symptoms WHERE incident_id IN "
                "(SELECT incident_id FROM incidents WHERE device_id = %s)", (device,))
            cur.execute("DELETE FROM incidents WHERE device_id = %s", (device,))
            cur.execute("DELETE FROM metrics WHERE device_id = %s", (device,))
            cur.execute("DELETE FROM devices WHERE device_id = %s", (device,))
        store.commit()
        store.close()
