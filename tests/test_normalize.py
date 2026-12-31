"""Normalizer unit tests: no Kafka and no database required."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mamscn.pipeline.normalize import Normalizer
from mamscn.pipeline.oid_map import COUNTER32_MAX, SYS_UPTIME_OID, lookup
from mamscn.pipeline.schemas import RawPoll

IF_IN_OCTETS = "1.3.6.1.2.1.2.2.1.10.11"
T0 = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)


def make_poll(varbinds, at, error=None, uptime=10_000):
    binds = dict(varbinds)
    if uptime is not None:
        binds.setdefault(SYS_UPTIME_OID, str(uptime))
    return RawPoll(
        device_id="switch-01",
        hostname="switch-01",
        address="127.0.0.1:11611",
        device_type="generic",
        collector="test",
        polled_at=at.isoformat(),
        varbinds={} if error else binds,
        error=error,
    )


def rate_of(metrics, name, interface="11"):
    for m in metrics:
        if m.metric == name and m.interface == interface:
            return m
    raise AssertionError(f"{name} not produced: {[m.metric for m in metrics]}")


def test_interface_oid_resolves_index_not_metric_name():
    spec, interface = lookup(IF_IN_OCTETS)
    assert spec.metric == "interface.in_octets"
    assert interface == "11"


def test_first_sample_has_no_rate():
    n = Normalizer()
    metrics, _ = n.normalize(make_poll({IF_IN_OCTETS: "1000"}, T0))
    row = rate_of(metrics, "interface.in_octets_per_sec")
    assert row.quality == "first_sample"
    assert row.value is None


def test_counter_is_differentiated_into_a_rate():
    n = Normalizer()
    n.normalize(make_poll({IF_IN_OCTETS: "1000"}, T0))
    metrics, _ = n.normalize(
        make_poll({IF_IN_OCTETS: "2000"}, T0 + timedelta(seconds=10))
    )
    row = rate_of(metrics, "interface.in_octets_per_sec")
    assert row.quality == "valid"
    assert row.value == pytest.approx(100.0)
    assert row.unit == "octets_per_second"


def test_absolute_reading_is_kept_alongside_the_rate():
    n = Normalizer()
    metrics, _ = n.normalize(make_poll({IF_IN_OCTETS: "1000"}, T0))
    absolute = rate_of(metrics, "interface.in_octets")
    assert absolute.value == 1000.0
    assert absolute.raw_oid == IF_IN_OCTETS
    assert absolute.raw_value == "1000"


def test_rollover_wraps_at_counter_width():
    n = Normalizer()
    n.normalize(make_poll({IF_IN_OCTETS: str(COUNTER32_MAX - 500)}, T0))
    metrics, _ = n.normalize(
        make_poll({IF_IN_OCTETS: "500"}, T0 + timedelta(seconds=10))
    )
    row = rate_of(metrics, "interface.in_octets_per_sec")
    assert row.quality == "rollover"
    assert row.value == pytest.approx(100.0)


def test_implausible_backward_jump_is_a_reset_not_a_rollover():
    n = Normalizer()
    n.normalize(make_poll({IF_IN_OCTETS: "5_000_000_000".replace("_", "")}, T0))
    metrics, _ = n.normalize(
        make_poll({IF_IN_OCTETS: "10"}, T0 + timedelta(seconds=10))
    )
    row = rate_of(metrics, "interface.in_octets_per_sec")
    assert row.quality == "reset"
    assert row.value is None


def test_device_reboot_invalidates_the_rate():
    n = Normalizer()
    n.normalize(make_poll({IF_IN_OCTETS: "5000"}, T0, uptime=900_000))
    metrics, events = n.normalize(
        make_poll({IF_IN_OCTETS: "6000"}, T0 + timedelta(seconds=10), uptime=100)
    )
    row = rate_of(metrics, "interface.in_octets_per_sec")
    assert row.quality == "reset"
    assert row.value is None
    assert any(e.kind == "device.restarted" for e in events)


def test_failed_poll_is_unavailable_never_zero():
    n = Normalizer()
    metrics, events = n.normalize(
        make_poll({}, T0, error="No SNMP response received before timeout")
    )
    assert len(metrics) == 1
    assert metrics[0].metric == "device.reachable"
    assert metrics[0].quality == "unavailable"
    assert metrics[0].value is None
    assert events[0].kind == "poll.failed"


def test_rate_is_not_computed_across_a_long_gap():
    n = Normalizer()
    n.normalize(make_poll({IF_IN_OCTETS: "1000"}, T0))
    metrics, _ = n.normalize(
        make_poll({IF_IN_OCTETS: "2000"}, T0 + timedelta(hours=2))
    )
    row = rate_of(metrics, "interface.in_octets_per_sec")
    assert row.quality == "suspect"
    assert row.value is None


def test_failed_poll_drops_stale_counter_state():
    n = Normalizer()
    n.normalize(make_poll({IF_IN_OCTETS: "1000"}, T0))
    n.normalize(make_poll({}, T0 + timedelta(seconds=10), error="timeout"))
    metrics, _ = n.normalize(
        make_poll({IF_IN_OCTETS: "9999"}, T0 + timedelta(seconds=20))
    )
    # The gap length is unknown, so the next reading starts a new series.
    assert rate_of(metrics, "interface.in_octets_per_sec").quality == "first_sample"


def test_non_numeric_value_is_suspect_not_dropped():
    n = Normalizer()
    metrics, _ = n.normalize(make_poll({IF_IN_OCTETS: "No Such Object"}, T0))
    row = rate_of(metrics, "interface.in_octets")
    assert row.quality == "suspect"
    assert row.value is None
    assert row.raw_value == "No Such Object"
