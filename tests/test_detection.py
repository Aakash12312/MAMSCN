"""Rules, baselines and correlation. Pure logic: no database."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mamscn.detection import baselines as bl
from mamscn.detection.correlate import correlate
from mamscn.detection.model import Point, Series, Symptom, worst
from mamscn.detection.rules import (
    IF_STATUS_DOWN,
    IF_STATUS_UP,
    RuleConfig,
    detect_high_utilization,
    detect_link_down,
    detect_missing_heartbeat,
    evaluate,
)

T0 = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
CFG = RuleConfig(min_duration=timedelta(seconds=30), min_samples=3)


def series(metric, values, interface="11", device="switch-01", step=10, quality="valid"):
    points = []
    for i, v in enumerate(values):
        q = quality if not isinstance(v, tuple) else v[1]
        val = v if not isinstance(v, tuple) else v[0]
        points.append(Point(T0 + timedelta(seconds=i * step), val, q))
    return Series(device, metric, interface, points)


# --------------------------------------------------------------- rules
def test_sustained_link_down_raises_one_symptom():
    s = series("interface.oper_status", [IF_STATUS_DOWN] * 6)
    found = detect_link_down(s, CFG)
    assert len(found) == 1
    assert found[0].severity == "critical"
    assert found[0].interface == "11"


def test_single_bad_sample_is_not_an_incident():
    s = series("interface.oper_status",
               [IF_STATUS_UP, IF_STATUS_DOWN, IF_STATUS_UP, IF_STATUS_UP])
    assert detect_link_down(s, CFG) == []


def test_flapping_below_min_samples_does_not_fire():
    s = series("interface.oper_status",
               [IF_STATUS_DOWN, IF_STATUS_UP] * 5)
    assert detect_link_down(s, CFG) == []


def test_two_separate_outages_produce_two_symptoms():
    s = series(
        "interface.oper_status",
        [IF_STATUS_DOWN] * 4 + [IF_STATUS_UP] * 4 + [IF_STATUS_DOWN] * 4,
    )
    assert len(detect_link_down(s, CFG)) == 2


def test_a_gap_breaks_a_run_rather_than_extending_it():
    # Down, then unobservable, then down again: we cannot claim it stayed down.
    s = series(
        "interface.oper_status",
        [(IF_STATUS_DOWN, "valid"), (IF_STATUS_DOWN, "valid"),
         (None, "unavailable"),
         (IF_STATUS_DOWN, "valid"), (IF_STATUS_DOWN, "valid")],
    )
    assert detect_link_down(s, CFG) == []


def test_error_rate_fires_only_above_threshold():
    cfg = RuleConfig(min_duration=timedelta(seconds=30), min_samples=3,
                     error_rate_threshold=1.0)
    quiet = series("interface.in_errors_per_sec", [0.1] * 6)
    noisy = series("interface.in_errors_per_sec", [5.0] * 6)
    assert evaluate([quiet], T0 + timedelta(minutes=1), cfg) == []
    found = evaluate([noisy], T0 + timedelta(minutes=1), cfg)
    assert [s.detector for s in found] == ["error_rate"]
    assert found[0].details["peak"] == 5.0


def test_utilization_needs_a_known_link_speed():
    s = series("interface.in_octets_per_sec", [1.2e9] * 6)      # ~9.6 Gbps
    assert detect_high_utilization(s, CFG, None) == []
    found = detect_high_utilization(s, CFG, 10e9)
    assert len(found) == 1
    assert found[0].details["peak_utilization"] == pytest.approx(0.96, abs=0.01)


def test_utilization_on_a_fast_port_is_not_saturation():
    s = series("interface.in_octets_per_sec", [1.2e8] * 6)      # ~960 Mbps
    assert detect_high_utilization(s, CFG, 10e9) == []
    assert len(detect_high_utilization(s, CFG, 1e9)) == 1


def test_missing_heartbeat_uses_quality_not_value():
    pts = [Point(T0 + timedelta(minutes=i), None, "unavailable") for i in range(10)]
    s = Series("router-01", "device.reachable", "-", pts)
    found = detect_missing_heartbeat(s, CFG, T0 + timedelta(minutes=10))
    assert len(found) == 1
    assert found[0].severity == "critical"
    assert found[0].details["failed_polls"] == 10


def test_brief_poll_failure_is_not_a_missing_heartbeat():
    pts = [Point(T0, 1.0, "valid"), Point(T0 + timedelta(seconds=10), None, "unavailable")]
    s = Series("router-01", "device.reachable", "-", pts)
    assert detect_missing_heartbeat(s, CFG, T0 + timedelta(seconds=20)) == []


# ----------------------------------------------------------- baselines
def test_baseline_needs_enough_history():
    assert bl.compute_baseline(series("interface.in_octets_per_sec", [1.0] * 5)) is None
    assert bl.compute_baseline(series("interface.in_octets_per_sec", [1.0] * 30)) is not None


def test_mad_resists_outliers_that_would_move_a_mean():
    values = [10.0] * 29 + [10_000.0]
    base = bl.compute_baseline(series("interface.in_octets_per_sec", values))
    assert base.median == 10.0
    assert base.mad == 0.0            # 29 of 30 samples are identical


def test_flat_series_yields_no_deviation_signal():
    base = bl.compute_baseline(series("interface.in_octets_per_sec", [10.0] * 30))
    # A zero-MAD baseline must not report every later value as infinitely odd.
    assert base.deviation(5000.0) == 0.0
    assert bl.detect_deviations(series("interface.in_octets_per_sec", [5000.0] * 6),
                                base, CFG) == []


def test_sustained_departure_from_baseline_is_flagged():
    history = series("interface.in_octets_per_sec",
                     [10.0 + (i % 5) for i in range(60)])
    base = bl.compute_baseline(history)
    current = series("interface.in_octets_per_sec", [500.0] * 6)
    found = bl.detect_deviations(current, base, CFG)
    assert len(found) == 1
    assert found[0].detector == "baseline_deviation"
    assert found[0].details["sigma"] > 6


def test_normal_variation_is_not_flagged():
    history = series("interface.in_octets_per_sec",
                     [10.0 + (i % 5) for i in range(60)])
    base = bl.compute_baseline(history)
    current = series("interface.in_octets_per_sec", [12.0] * 6)
    assert bl.detect_deviations(current, base, CFG) == []


def test_split_keeps_the_anomaly_out_of_its_own_baseline():
    s = series("interface.in_octets_per_sec", [10.0] * 40 + [900.0] * 10)
    cut = T0 + timedelta(seconds=40 * 10)
    history, current = bl.split_baseline_and_window(s, cut)
    assert len(history) == 40 and len(current) == 10
    assert bl.compute_baseline(history).median == 10.0


# --------------------------------------------------------- correlation
def symptom(device, detector, start_min, severity="warning", interface="-"):
    start = T0 + timedelta(minutes=start_min)
    return Symptom(device_id=device, detector=detector, summary=f"{detector} on {device}",
                   started_at=start, last_seen_at=start + timedelta(minutes=1),
                   severity=severity, metric="m", interface=interface)


def test_many_symptoms_on_one_device_become_one_incident():
    found = correlate([
        symptom("switch-01", "link_down", 0, "critical"),
        symptom("switch-01", "error_rate", 0),
        symptom("switch-01", "discard_rate", 1),
        symptom("switch-01", "baseline_deviation", 1),
    ])
    assert len(found) == 1
    assert len(found[0].symptoms) == 4
    assert found[0].severity == "critical"
    assert "Interface down" in found[0].title


def test_distant_symptoms_stay_separate_incidents():
    found = correlate([
        symptom("switch-01", "error_rate", 0),
        symptom("switch-01", "error_rate", 120),
    ])
    assert len(found) == 2


def test_neighbour_symptoms_join_the_same_incident():
    found = correlate(
        [symptom("switch-01", "link_down", 0, "critical"),
         symptom("server-01", "baseline_deviation", 0)],
        links={"switch-01": {"server-01"}, "server-01": {"switch-01"}},
    )
    assert len(found) == 1
    assert found[0].device_id == "switch-01"        # the severe signal is the root
    assert "neighbour" in found[0].title


def test_unrelated_devices_do_not_merge_without_a_link():
    found = correlate([
        symptom("switch-01", "link_down", 0, "critical"),
        symptom("printer-09", "baseline_deviation", 0),
    ])
    assert len(found) == 2


def test_fingerprint_is_stable_across_runs():
    first = correlate([symptom("switch-01", "link_down", 0, "critical"),
                       symptom("switch-01", "error_rate", 0)])
    second = correlate([symptom("switch-01", "link_down", 0, "critical"),
                        symptom("switch-01", "error_rate", 0),
                        symptom("switch-01", "discard_rate", 1)])
    # A new symptom must not change the key, or it would open a second
    # incident for a fault that is already open.
    assert first[0].fingerprint == second[0].fingerprint


def test_worst_severity_wins():
    assert worst(["info", "critical", "warning"]) == "critical"
    assert worst([]) == "info"


def test_no_symptoms_means_no_incidents():
    assert correlate([]) == []
