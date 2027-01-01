"""Dashboard API tests, against the recorded CSV source."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.sources import CsvSource


@pytest.fixture(scope="module")
def client(monkeypatch_module=None):
    import api.main as main
    main._source = CsvSource()
    with TestClient(main.app) as c:
        yield c


def test_health_names_its_source(client):
    body = client.get("/api/health").json()
    assert body["source"] == "csv"
    assert "note" in body          # says it is not a live pipeline


def test_summary(client):
    body = client.get("/api/summary?minutes=60").json()
    assert body["samples"] > 0
    assert 0.0 <= body["anomaly_rate"] <= 1.0


def test_series_is_bucketed(client):
    points = client.get("/api/series?minutes=60&bucket_seconds=60").json()
    assert points
    assert {"bucket", "samples", "anomalies"} <= set(points[0])


def test_recorded_data_contains_no_anomalies(client):
    """Corroborates the threshold bug from the other direction: 442 recorded
    rows, every one labelled Normal."""
    assert client.get("/api/anomalies").json() == []


def test_devices(client):
    rows = client.get("/api/devices").json()
    assert rows and rows[0]["samples"] > 0


def test_model_endpoint_serves_metadata_not_estimators(client):
    response = client.get("/api/model")
    if response.status_code == 503:
        pytest.skip("no trained artifact in this checkout")
    body = response.json()
    assert "threshold" in body and "metrics" in body
    assert "model" not in body and "scaler" not in body


def test_window_bounds_are_enforced(client):
    assert client.get("/api/summary?minutes=0").status_code == 422
    assert client.get("/api/summary?minutes=99999").status_code == 422


def test_csv_source_counts_polls_not_feature_rows():
    """The CSV writes one line per metric per poll; counting lines would
    multiply every figure by the number of features."""
    source = CsvSource()
    import pandas as pd
    raw = len(pd.read_csv("snmp_consumed_ai.csv"))
    assert source.health()["rows"] < raw


def test_anomaly_types_endpoint(client):
    rows = client.get("/api/anomaly-types?minutes=1440").json()
    assert isinstance(rows, list)
    # The recorded data has no anomalies, so this is empty by construction.
    for row in rows:
        assert {"type", "count", "share"} <= set(row)


def test_score_histogram_has_bins_and_a_threshold(client):
    body = client.get("/api/score-histogram?minutes=1440&bins=8").json()
    assert len(body["bins"]) == 8
    first = body["bins"][0]
    assert first["start"] < first["end"]
    assert first["normal"] + first["anomalies"] >= 0
    # The threshold comes from the artifact, not the caller.
    assert body["threshold"] is None or isinstance(body["threshold"], float)


def test_histogram_counts_match_the_sample_total(client):
    body = client.get("/api/score-histogram?minutes=1440&bins=12").json()
    total = sum(b["normal"] + b["anomalies"] for b in body["bins"])
    summary = client.get("/api/summary?minutes=1440").json()
    assert total == summary["samples"]


def test_histogram_bin_count_is_bounded(client):
    assert client.get("/api/score-histogram?bins=200").status_code == 422
    assert client.get("/api/score-histogram?bins=1").status_code == 422
