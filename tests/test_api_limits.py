"""Server-side limit enforcement. Pure: no database, no HTTP."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mamscn.api.limits import (
    LIMITS,
    Limits,
    ToolError,
    check_device_id,
    check_interface,
    check_limit,
    check_metric,
    check_query_text,
    check_window,
)

NOW = datetime.now(timezone.utc)


@pytest.mark.parametrize("value", ["switch-01", "router.core.1", "10.0.0.1:161", "a"])
def test_valid_device_ids_pass(value):
    assert check_device_id(value) == value


@pytest.mark.parametrize("value", ["", "has space", "x" * 65, "'; DROP TABLE--",
                                   "../etc/passwd", "a\nb"])
def test_malformed_device_ids_are_refused(value):
    with pytest.raises(ToolError) as err:
        check_device_id(value)
    assert err.value.field == "device_id"


@pytest.mark.parametrize("value", ["interface.in_errors_per_sec", "device.uptime",
                                   "tcp.out_rsts"])
def test_valid_metric_names_pass(value):
    assert check_metric(value) == value


@pytest.mark.parametrize("value", ["Interface.Errors", "metric;drop", "", "1.2.3"])
def test_malformed_metric_names_are_refused(value):
    with pytest.raises(ToolError):
        check_metric(value)


def test_interface_is_optional():
    assert check_interface(None) is None
    assert check_interface("Gi0/0/1") == "Gi0/0/1"


def test_window_must_be_timezone_aware():
    naive = datetime(2026, 12, 24, 9, 0)
    with pytest.raises(ToolError):
        check_window(naive, naive + timedelta(hours=1))


def test_window_must_move_forwards():
    with pytest.raises(ToolError) as err:
        check_window(NOW, NOW - timedelta(hours=1))
    assert err.value.field == "end"


def test_oversized_window_is_refused_with_a_usable_message():
    with pytest.raises(ToolError) as err:
        check_window(NOW - timedelta(days=5), NOW)
    message = str(err.value)
    assert "exceeds the maximum" in message
    assert "narrow the range" in message       # tells the agent what to do next


def test_window_is_normalized_to_utc():
    offset = timezone(timedelta(hours=5, minutes=30))
    start, end = check_window(
        (NOW - timedelta(hours=1)).astimezone(offset), NOW.astimezone(offset)
    )
    assert start.tzinfo == timezone.utc and end.tzinfo == timezone.utc


def test_lookback_beyond_the_retention_limit_is_refused():
    old = NOW - timedelta(days=40)
    with pytest.raises(ToolError) as err:
        check_window(old, old + timedelta(hours=1))
    assert err.value.field == "start"


def test_limit_defaults_to_the_maximum():
    assert check_limit(None) == LIMITS.max_rows


def test_oversized_limit_is_clamped_not_refused():
    # Asking for too many rows is not worth failing an investigation step over.
    assert check_limit(10_000_000) == LIMITS.max_rows


def test_limit_below_one_is_refused():
    with pytest.raises(ToolError):
        check_limit(0)


def test_custom_limits_are_honoured():
    tight = Limits(max_rows=10, max_window=timedelta(minutes=5))
    assert check_limit(500, tight) == 10
    with pytest.raises(ToolError):
        check_window(NOW - timedelta(hours=1), NOW, tight)


def test_empty_query_is_refused():
    with pytest.raises(ToolError):
        check_query_text("   ")


def test_overlong_query_is_refused():
    with pytest.raises(ToolError):
        check_query_text("x" * (LIMITS.max_query_chars + 1))
