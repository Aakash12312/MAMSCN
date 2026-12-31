"""Server-side limits.

The agent is not trusted to bound its own queries, so every limit is enforced
here rather than being a convention in a prompt. A model that asks for a year
of samples gets a refusal with a reason it can act on, not a timeout and not
200 MB of rows.

These limits also cap the blast radius of prompt injection: retrieved runbook
text is untrusted, and if it ever talks a model into requesting everything,
the request still fails here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# Device and metric identifiers are matched, not interpolated. Parameters are
# always bound; this is defence in depth and a clearer error than a SQL fault.
DEVICE_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")
METRIC_NAME = re.compile(r"\A[a-z][a-z0-9_]*(\.[a-z0-9_]+)*\Z")
INTERFACE = re.compile(r"\A[A-Za-z0-9._/-]{1,32}\Z")


@dataclass(frozen=True)
class Limits:
    max_rows: int = 1000
    max_window: timedelta = timedelta(hours=24)
    max_devices: int = 50
    max_query_chars: int = 500
    max_results: int = 20
    # Refuse a window that starts before this much history; keeps a runaway
    # agent from scanning the whole hypertable.
    max_lookback: timedelta = timedelta(days=30)


LIMITS = Limits()


class ToolError(ValueError):
    """A refusal the agent can act on: says what was wrong and what is allowed."""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


def check_device_id(value: str) -> str:
    if not DEVICE_ID.match(value or ""):
        raise ToolError(
            "device_id must be 1-64 characters of letters, digits, '.', '_', "
            "':' or '-'", field="device_id",
        )
    return value


def check_metric(value: str) -> str:
    if not METRIC_NAME.match(value or ""):
        raise ToolError(
            "metric must be a dotted lowercase name such as "
            "'interface.in_errors_per_sec'", field="metric",
        )
    return value


def check_interface(value: str | None) -> str | None:
    if value is None:
        return None
    if not INTERFACE.match(value):
        raise ToolError("interface must be 1-32 characters", field="interface")
    return value


def check_window(
    start: datetime, end: datetime, limits: Limits = LIMITS
) -> tuple[datetime, datetime]:
    """Validate and normalize a time range to UTC."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ToolError("start and end must carry a timezone", field="start")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)

    if end <= start:
        raise ToolError("end must be after start", field="end")
    if end - start > limits.max_window:
        raise ToolError(
            f"window of {end - start} exceeds the maximum of {limits.max_window}; "
            "narrow the range or aggregate instead", field="end",
        )
    if datetime.now(timezone.utc) - start > limits.max_lookback:
        raise ToolError(
            f"start is further back than the {limits.max_lookback.days}-day limit",
            field="start",
        )
    return start, end


def check_limit(value: int | None, limits: Limits = LIMITS) -> int:
    if value is None:
        return limits.max_rows
    if value < 1:
        raise ToolError("limit must be at least 1", field="limit")
    # Clamped rather than refused: a too-large limit is not a mistake worth
    # failing a whole investigation step over.
    return min(value, limits.max_rows)


def check_query_text(value: str, limits: Limits = LIMITS) -> str:
    value = (value or "").strip()
    if not value:
        raise ToolError("query must not be empty", field="query")
    if len(value) > limits.max_query_chars:
        raise ToolError(
            f"query exceeds {limits.max_query_chars} characters", field="query"
        )
    return value
