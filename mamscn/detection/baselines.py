"""Rolling statistical baselines.

Median and MAD rather than mean and standard deviation: network metrics are
spiky, and one burst moves a mean enough to hide the next hour of real
deviation. MAD is unmoved by a minority of outliers, which is the behaviour we
want from a baseline.

This is the NetSage "statistical detection" step, and the comparison point for
Isolation Forest: a learned detector has to beat this before it earns a place
on the path.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from statistics import median

from .model import Series, Symptom
from .rules import RuleConfig

# Scale factor making MAD a consistent estimator of sigma for normal data.
MAD_TO_SIGMA = 1.4826

# Below this many samples a baseline is not worth trusting.
MIN_BASELINE_SAMPLES = 20


@dataclass(frozen=True)
class Baseline:
    device_id: str
    metric: str
    interface: str
    window: str
    median: float
    mad: float
    sample_count: int

    def deviation(self, value: float) -> float:
        """Robust z-score. Returns 0.0 when the series is flat.

        A zero MAD means every sample was identical; reporting an infinite
        deviation for the first different value would fire on any flat
        counter waking up, so a flat series yields no deviation signal.
        """
        if self.mad <= 0:
            return 0.0
        return abs(value - self.median) / (MAD_TO_SIGMA * self.mad)


def compute_baseline(
    series: Series, window: str = "24h", min_samples: int = MIN_BASELINE_SAMPLES
) -> Baseline | None:
    """Baseline from the usable points of a series, or None if too sparse."""
    values = series.values()
    if len(values) < min_samples:
        return None
    centre = median(values)
    spread = median([abs(v - centre) for v in values])
    return Baseline(
        device_id=series.device_id,
        metric=series.metric,
        interface=series.interface,
        window=window,
        median=centre,
        mad=spread,
        sample_count=len(values),
    )


def detect_deviations(
    series: Series,
    baseline: Baseline,
    config: RuleConfig | None = None,
    k: float = 6.0,
) -> list[Symptom]:
    """Sustained departure from the baseline.

    `k` is in robust-sigma units. 6 is deliberately high: this runs over every
    series on every device, and the cost of a loose threshold is an incident
    table nobody reads.
    """
    config = config or RuleConfig()
    if baseline.mad <= 0 or baseline.sample_count < MIN_BASELINE_SAMPLES:
        return []

    from .rules import sustained_runs  # local import: avoids a cycle at import time

    runs = sustained_runs(series, lambda v: baseline.deviation(v) >= k, config)
    symptoms: list[Symptom] = []
    for run in runs:
        direction = "above" if run.peak > baseline.median else "below"
        symptoms.append(
            Symptom(
                device_id=series.device_id,
                detector="baseline_deviation",
                severity="warning",
                metric=series.metric,
                interface=series.interface,
                summary=(
                    f"{series.metric} on {series.interface} {direction} baseline "
                    f"({run.peak:.2f} vs median {baseline.median:.2f}, "
                    f"{baseline.deviation(run.peak):.1f} sigma)"
                ),
                started_at=run.start,
                last_seen_at=run.end,
                details={
                    "baseline_median": baseline.median,
                    "baseline_mad": baseline.mad,
                    "baseline_window": baseline.window,
                    "baseline_samples": baseline.sample_count,
                    "peak": run.peak,
                    "sigma": round(baseline.deviation(run.peak), 2),
                    "k": k,
                },
            )
        )
    return symptoms


def split_baseline_and_window(
    series: Series, window_start: datetime
) -> tuple[Series, Series]:
    """Split a series into the history that trains the baseline and the window
    being judged, so a sustained anomaly does not quietly become the norm."""
    history = Series(
        series.device_id, series.metric, series.interface,
        [p for p in series if p.observed_at < window_start],
    )
    current = Series(
        series.device_id, series.metric, series.interface,
        [p for p in series if p.observed_at >= window_start],
    )
    return history, current
