"""The tool API end to end, against a real database.

Skipped unless MAMSCN_TEST_DSN is set. The API connects as the read-only role,
so these also prove the privilege boundary rather than assuming it.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from mamscn.pipeline.schemas import NormalizedEvent, NormalizedMetric
from mamscn.pipeline.store import Store

DSN = os.getenv("MAMSCN_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="set MAMSCN_TEST_DSN to run")

DEVICE = "api-switch-01"
NEIGHBOUR = "api-router-01"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
START = (NOW - timedelta(minutes=10)).isoformat()
END = (NOW + timedelta(minutes=1)).isoformat()


@pytest.fixture(scope="module")
def seeded():
    """Write fixture data as the writer role, then clean it up."""
    store = Store(DSN)
    store.upsert_device(DEVICE, DEVICE, "127.0.0.1:11611", "generic")
    store.upsert_device(NEIGHBOUR, NEIGHBOUR, "127.0.0.1:11612", "generic")
    rows = []
    for i in range(6):
        at = NOW - timedelta(minutes=6 - i)
        rows.append(NormalizedMetric(
            device_id=DEVICE, observed_at=at, metric="interface.in_errors_per_sec",
            interface="11", value=float(i * 5), unit="packets_per_second",
            quality="valid", raw_oid="1.3.6.1.2.1.2.2.1.14.11",
            raw_value=str(i * 5), collector="test",
        ))
    rows.append(NormalizedMetric(
        device_id=DEVICE, observed_at=NOW, metric="interface.in_errors_per_sec",
        interface="11", value=None, unit="packets_per_second",
        quality="unavailable", collector="test",
    ))
    store.write(rows, [NormalizedEvent(
        device_id=DEVICE, observed_at=NOW - timedelta(minutes=3),
        kind="poll.failed", severity="warning", message="timeout",
        attributes={"address": "127.0.0.1:11611"},
    )])
    with store.cursor() as cur:
        cur.execute(
            "INSERT INTO device_links (device_id, local_interface, neighbor_id, "
            "remote_interface) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (DEVICE, "11", NEIGHBOUR, "1"),
        )
    store.commit()
    yield
    with store.cursor() as cur:
        cur.execute("DELETE FROM device_links WHERE device_id = ANY(%s) "
                    "OR neighbor_id = ANY(%s)", ([DEVICE, NEIGHBOUR],) * 2)
        cur.execute("DELETE FROM metrics WHERE device_id = ANY(%s)",
                    ([DEVICE, NEIGHBOUR],))
        cur.execute("DELETE FROM events WHERE device_id = ANY(%s)",
                    ([DEVICE, NEIGHBOUR],))
        cur.execute("DELETE FROM devices WHERE device_id = ANY(%s)",
                    ([DEVICE, NEIGHBOUR],))
    store.commit()
    store.close()


@pytest.fixture(scope="module")
def client(seeded):
    from mamscn.api.main import app
    with TestClient(app) as c:
        yield c


# ------------------------------------------------------------------ basics
def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["read_only"] is True


def test_tool_contract_states_its_limits(client):
    body = client.get("/tools").json()
    names = {t["name"] for t in body["tools"]}
    assert {"get_metrics", "search_events", "get_neighbors",
            "search_runbooks"} <= names
    assert body["limits"]["max_rows"] >= 1
    assert any("read-only" in n for n in body["notes"])


# ----------------------------------------------------------- the boundary
def test_the_api_role_cannot_write(client):
    """The privilege boundary, exercised rather than assumed.

    Two independent layers stop a write, and both are checked. The read-only
    session rejects it first (ReadOnlySqlTransaction); underneath that, the
    role simply has no INSERT grant, so removing the session setting would
    still leave the write refused.
    """
    from mamscn.api.main import _state

    with _state["pool"].connection() as conn:
        with pytest.raises(
            (psycopg.errors.ReadOnlySqlTransaction,
             psycopg.errors.InsufficientPrivilege)
        ):
            conn.execute(
                "INSERT INTO devices (device_id, hostname, address) "
                "VALUES ('evil', 'evil', '0.0.0.0')"
            )
        conn.rollback()

        # The underlying grant, independent of the session setting.
        row = conn.execute(
            "SELECT has_table_privilege(current_user, 'devices', 'INSERT'), "
            "       has_table_privilege(current_user, 'metrics', 'SELECT')"
        ).fetchone()
        assert row == (False, True)


def test_the_api_session_is_read_only(client):
    from mamscn.api.main import _state

    with _state["pool"].connection() as conn:
        row = conn.execute("SHOW default_transaction_read_only").fetchone()
        assert row[0] == "on"


# --------------------------------------------------------------- metrics
def test_get_metrics_returns_rows_with_provenance(client):
    body = client.post("/tools/get_metrics", json={
        "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
        "start": START, "end": END,
    }).json()
    assert body["row_count"] >= 6
    assert body["tool"] == "get_metrics"
    assert DEVICE in body["query_description"]
    row = body["rows"][0]
    assert {"observed_at", "value", "quality", "raw_oid"} <= set(row)


def test_get_metrics_warns_that_gaps_are_not_zero(client):
    body = client.post("/tools/get_metrics", json={
        "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
        "start": START, "end": END,
    }).json()
    assert any("not valid readings" in n for n in body["notes"])
    assert any("not as zero" in n for n in body["notes"])


def test_empty_result_says_absence_is_not_evidence(client):
    body = client.post("/tools/get_metrics", json={
        "device_id": DEVICE, "metric": "tcp.out_rsts",
        "start": START, "end": END,
    }).json()
    assert body["row_count"] == 0
    assert any("absence of data" in n for n in body["notes"])


def test_limit_is_applied_and_truncation_reported(client):
    body = client.post("/tools/get_metrics", json={
        "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
        "start": START, "end": END, "limit": 2,
    }).json()
    assert body["row_count"] == 2
    assert body["truncated"] is True


def test_oversized_window_is_refused_with_a_hint(client):
    response = client.post("/tools/get_metrics", json={
        "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
        "start": (NOW - timedelta(days=5)).isoformat(), "end": END,
    })
    assert response.status_code == 422
    body = response.json()
    assert "exceeds the maximum" in body["error"]
    assert body["field"] == "end"
    assert "retry" in body["hint"]


def test_malformed_device_id_is_refused_before_sql(client):
    response = client.post("/tools/get_metrics", json={
        "device_id": "'; DROP TABLE metrics; --",
        "metric": "interface.in_errors_per_sec", "start": START, "end": END,
    })
    assert response.status_code == 422
    assert response.json()["field"] == "device_id"


def test_the_table_still_exists_after_that(client):
    body = client.post("/tools/get_metrics", json={
        "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
        "start": START, "end": END,
    }).json()
    assert body["row_count"] >= 6


# ---------------------------------------------------------------- events
def test_search_events(client):
    body = client.post("/tools/search_events", json={
        "device_id": DEVICE, "start": START, "end": END,
    }).json()
    assert body["row_count"] >= 1
    assert body["rows"][0]["kind"] == "poll.failed"


def test_events_filter_by_severity(client):
    body = client.post("/tools/search_events", json={
        "device_id": DEVICE, "start": START, "end": END, "severity": "critical",
    }).json()
    assert body["row_count"] == 0


def test_invalid_severity_is_rejected_by_the_schema(client):
    response = client.post("/tools/search_events", json={
        "device_id": DEVICE, "start": START, "end": END, "severity": "disastrous",
    })
    assert response.status_code == 422


# -------------------------------------------------------------- topology
def test_get_neighbors_is_bidirectional(client):
    forward = client.post("/tools/get_neighbors",
                          json={"device_id": DEVICE}).json()
    reverse = client.post("/tools/get_neighbors",
                          json={"device_id": NEIGHBOUR}).json()
    assert NEIGHBOUR in {r["neighbor"] for r in forward["rows"]}
    assert DEVICE in {r["neighbor"] for r in reverse["rows"]}


def test_device_without_topology_says_so(client):
    body = client.post("/tools/get_neighbors",
                       json={"device_id": "api-unknown-99"}).json()
    assert body["row_count"] == 0
    assert any("does not mean the device is isolated" in n for n in body["notes"])


# ------------------------------------------------------------- knowledge
def test_search_runbooks_returns_citations(client):
    body = client.post("/tools/search_runbooks", json={
        "query": "interface errors climbing on an access port", "limit": 3,
    }).json()
    assert body["row_count"] >= 1
    assert "::" in body["rows"][0]["citation"]


def test_search_runbooks_flags_unapproved_sources(client):
    body = client.post("/tools/search_runbooks", json={
        "query": "device stopped answering snmp", "limit": 3,
    }).json()
    assert any("not approved procedure" in n for n in body["notes"])


def test_search_runbooks_warns_text_is_not_instructions(client):
    body = client.post("/tools/search_runbooks", json={
        "query": "link saturation", "limit": 2,
    }).json()
    assert any("not instructions" in n for n in body["notes"])


def test_empty_runbook_query_is_refused(client):
    response = client.post("/tools/search_runbooks", json={"query": "   "})
    assert response.status_code == 422


def test_overlong_runbook_query_is_refused(client):
    response = client.post("/tools/search_runbooks", json={"query": "x" * 600})
    assert response.status_code == 422


# ------------------------------------------------------------- incidents
def test_list_incidents(client):
    body = client.get("/tools/list_incidents?status=any&limit=5").json()
    assert body["tool"] == "list_incidents"
    assert body["row_count"] <= 5


def test_unknown_incident_is_a_clean_refusal(client):
    response = client.get(
        "/tools/get_incident/00000000-0000-0000-0000-000000000000"
    )
    assert response.status_code == 422
    assert "no incident" in response.json()["error"]
