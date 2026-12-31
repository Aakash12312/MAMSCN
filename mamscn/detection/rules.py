"""Threshold rules.

Every rule requires a condition to be *sustained*: a single bad sample is
noise, and alerting on it is the fastest way to make the incident table
useless. Each rule states its evidence in `details` so an investigation can
cite the numbers rather than re-deriving them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .model import Series, Symptom

# ifOperStatus values (RFC 2863).
IF_STATUS_UP = 1.0
IF_STATUS_DOWN = 2.0


@dataclass(frozen=True)
class RuleConfig:
    # A condition must hold this long, over at least this many samples.
    min_duration: timedelta = timedelta(seconds=60)
    min_samples: int = 3
    # interface.in_errors_per_sec / out_errors_per_sec
    error_rate_threshold: float = 1.0
    # interface.in_discards_per_sec / out_discards_per_sec
    discard_rate_threshold: float = 1.0
    # Fraction of interface.speed above which a link counts as saturated.
    utilization_threshold: float = 0.90
    # No usable sample for this long means the device stopped answering.
    heartbeat_timeout: timedelta = timedelta(minutes=5)


@dataclass(frozen=True)
class _Run:
    start: datetime
    end: datetime
    samples: int
    peak: float


def sustained_runs(
    series: Series,
    predicate,
    config: RuleConfig,
) -> list[_Run]:
    """Maximal runs of consecutive usable points satisfying `predicate`.

    An unusable point (a gap, a reset) ends the run rather than extending it:
    we cannot claim a condition held through a period we could not observe.
    """
    runs: list[_Run] = []
    start: datetime | None = None
    last: datetime | None = None
    count = 0
    peak = 0.0

    def close() -> None:
        nonlocal start, last, count, peak
        if start is not None and last is not None:
            duration = last - start
            if count >= config.min_samples and duration >= config.min_duration:
                runs.append(_Run(start, last, count, peak))
        start, last, count, peak = None, None, 0, 0.0

    for point in series:
        if not point.usable or not predicate(point.value):
            close()
            continue
        if start is None:
            start, peak = point.observed_at, point.value    # type: ignore[assignment]
        last = point.observed_at
        count += 1
        peak = max(peak, point.value)                       # type: ignore[arg-type]
    close()
    return runs


# ------------------------------------------------------------------ rules
def detect_link_down(series: Series, config: RuleConfig) -> list[Symptom]:
    if series.metric != "interface.oper_status":
        return []
    return [
        Symptom(
            device_id=series.device_id,
            detector="link_down",
            severity="critical",
            metric=series.metric,
            interface=series.interface,
            summary=(
                f"interface {series.interface} down for "
                f"{int((run.end - run.start).total_seconds())}s"
            ),
            started_at=run.start,
            last_seen_at=run.end,
            details={"samples": run.samples, "oper_status": IF_STATUS_DOWN},
        )
        for run in sustained_runs(series, lambda v: v == IF_STATUS_DOWN, config)
    ]


def detect_error_rate(series: Series, config: RuleConfig) -> list[Symptom]:
    if not series.metric.endswith(("in_errors_per_sec", "out_errors_per_sec")):
        return []
    threshold = config.error_rate_threshold
    return [
        Symptom(
            device_id=series.device_id,
            detector="error_rate",
            severity="warning",
            metric=series.metric,
            interface=series.interface,
            summary=(
                f"{series.metric} on {series.interface} above {threshold}/s "
                f"(peak {run.peak:.2f}/s)"
            ),
            started_at=run.start,
            last_seen_at=run.end,
            details={"threshold": threshold, "peak": run.peak, "samples": run.samples},
        )
        for run in sustained_runs(series, lambda v: v > threshold, config)
    ]


def detect_discard_rate(series: Series, config: RuleConfig) -> list[Symptom]:
    if not series.metric.endswith(("in_discards_per_sec", "out_discards_per_sec")):
        return []
    threshold = config.discard_rate_threshold
    return [
        Symptom(
            device_id=series.device_id,
            detector="discard_rate",
            severity="warning",
            metric=series.metric,
            interface=series.interface,
            summary=(
                f"{series.metric} on {series.interface} above {threshold}/s "
                f"(peak {run.peak:.2f}/s)"
            ),
            started_at=run.start,
            last_seen_at=run.end,
            details={"threshold": threshold, "peak": run.peak, "samples": run.samples},
        )
        for run in sustained_runs(series, lambda v: v > threshold, config)
    ]


def detect_high_utilization(
    series: Series, config: RuleConfig, link_speed_bps: float | None
) -> list[Symptom]:
    """Utilization needs the port speed; without it we report nothing.

    Guessing a speed would turn a normal 1G link into a false saturation alarm
    on a 10G port.
    """
    if not series.metric.endswith(("in_octets_per_sec", "out_octets_per_sec")):
        return []
    if not link_speed_bps or link_speed_bps <= 0:
        return []
    limit = (link_speed_bps / 8.0) * config.utilization_threshold
    return [
        Symptom(
            device_id=series.device_id,
            detector="high_utilization",
            severity="warning",
            metric=series.metric,
            interface=series.interface,
            summary=(
                f"{series.metric} on {series.interface} above "
                f"{config.utilization_threshold:.0%} of link speed"
            ),
            started_at=run.start,
            last_seen_at=run.end,
            details={
                "link_speed_bps": link_speed_bps,
                "peak_octets_per_sec": run.peak,
                "peak_utilization": round(run.peak / (link_speed_bps / 8.0), 4),
                "samples": run.samples,
            },
        )
        for run in sustained_runs(series, lambda v: v > limit, config)
    ]


def detect_missing_heartbeat(
    series: Series, config: RuleConfig, window_end: datetime
) -> list[Symptom]:
    """A device that stopped answering, or a poll that keeps failing.

    Driven by quality, not by value: this is exactly why a failed poll is
    stored as 'unavailable' instead of zero.
    """
    if series.metric != "device.reachable":
        return []

    usable = [p for p in series if p.usable]
    unavailable = [p for p in series if p.quality == "unavailable"]
    if not unavailable:
        return []

    last_good = max((p.observed_at for p in usable), default=None)
    first_bad = min(p.observed_at for p in unavailable)
    last_bad = max(p.observed_at for p in unavailable)

    gap_start = last_good if last_good and last_good < first_bad else first_bad
    if window_end - gap_start < config.heartbeat_timeout:
        return []

    return [
        Symptom(
            device_id=series.device_id,
            detector="missing_heartbeat",
            severity="critical",
            metric=series.metric,
            interface="-",
            summary=(
                f"no successful poll for "
                f"{int((window_end - gap_start).total_seconds())}s"
            ),
            started_at=gap_start,
            last_seen_at=last_bad,
            details={
                "failed_polls": len(unavailable),
                "last_successful_poll": last_good.isoformat() if last_good else None,
            },
        )
    ]


def evaluate(
    series_list: list[Series],
    window_end: datetime,
    config: RuleConfig | None = None,
    link_speeds: dict[tuple[str, str], float] | None = None,
) -> list[Symptom]:
    """Run every rule over every series. Pure: no I/O."""
    config = config or RuleConfig()
    link_speeds = link_speeds or {}
    symptoms: list[Symptom] = []
    for series in series_list:
        symptoms += detect_link_down(series, config)
        symptoms += detect_error_rate(series, config)
        symptoms += detect_discard_rate(series, config)
        symptoms += detect_missing_heartbeat(series, config, window_end)
        symptoms += detect_high_utilization(
            series, config, link_speeds.get((series.device_id, series.interface))
        )
    return symptoms
