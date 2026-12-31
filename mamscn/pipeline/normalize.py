"""Turn raw polls into normalized metrics.

Three things the old inline consumer did not do:

1. Counters are differentiated into per-second rates against the previous
   reading, instead of being fed to the model as raw monotonic totals.
2. A negative delta is resolved as a rollover (wrap at the counter width) only
   when the resulting rate is plausible, and as a reset otherwise -- and a drop
   in sysUpTime means the device rebooted, so every counter on it is a reset.
3. A failed poll produces rows with quality='unavailable' and value=NULL.
   It is never recorded as zero, which would read as "no traffic".
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .oid_map import SYS_UPTIME_OID, OidSpec, lookup
from .schemas import NormalizedEvent, NormalizedMetric, RawPoll

# A gap longer than this makes a rate meaningless: report the raw counter only.
MAX_RATE_GAP_SECONDS = 900.0


@dataclass
class _Sample:
    observed_at: datetime
    value: float


class Normalizer:
    """Stateful: holds the previous reading per (device, metric, interface).

    State is in memory and rebuilt from the database on startup via
    `seed()`, so a restart costs one sample per series, not a bad rate.
    """

    def __init__(self) -> None:
        self._previous: dict[tuple[str, str, str], _Sample] = {}
        self._uptime: dict[str, float] = {}

    # ------------------------------------------------------------------ seed
    def seed(self, key: tuple[str, str, str], observed_at: datetime, value: float) -> None:
        self._previous[key] = _Sample(observed_at, value)

    # ------------------------------------------------------------- normalize
    def normalize(self, poll: RawPoll) -> tuple[list[NormalizedMetric], list[NormalizedEvent]]:
        observed_at = datetime.fromisoformat(poll.polled_at)

        if poll.error:
            return self._on_failed_poll(poll, observed_at)

        rebooted = self._check_reboot(poll, observed_at)

        metrics: list[NormalizedMetric] = []
        events: list[NormalizedEvent] = []

        if rebooted:
            events.append(NormalizedEvent(
                device_id=poll.device_id,
                observed_at=observed_at,
                kind="device.restarted",
                severity="warning",
                message="sysUpTime decreased: counters restarted",
            ))

        for oid, raw_value in poll.varbinds.items():
            resolved = lookup(oid, poll.device_type)
            if resolved is None:
                continue                      # unmapped OID: ignored, not guessed
            spec, interface = resolved

            numeric = _to_float(raw_value)
            if numeric is None:
                metrics.append(self._row(poll, observed_at, spec.metric, interface,
                                         None, spec.unit, "suspect", oid, raw_value))
                continue

            # The absolute reading is always stored: it is the evidence.
            metrics.append(self._row(poll, observed_at, spec.metric, interface,
                                     numeric, spec.unit, "valid", oid, raw_value))

            if spec.is_counter and spec.rate_metric:
                metrics.append(self._rate_row(poll, observed_at, spec, interface,
                                              numeric, oid, raw_value, rebooted))

        return metrics, events

    # ------------------------------------------------------------- internals
    def _on_failed_poll(
        self, poll: RawPoll, observed_at: datetime
    ) -> tuple[list[NormalizedMetric], list[NormalizedEvent]]:
        """Record the gap explicitly so detection can see missing data."""
        row = self._row(poll, observed_at, "device.reachable", "-",
                        None, "boolean", "unavailable", None, None)
        event = NormalizedEvent(
            device_id=poll.device_id,
            observed_at=observed_at,
            kind="poll.failed",
            severity="warning",
            message=poll.error,
            attributes={"address": poll.address, "collector": poll.collector},
        )
        # The previous counter samples are now stale by an unknown interval.
        for key in [k for k in self._previous if k[0] == poll.device_id]:
            self._previous.pop(key, None)
        return [row], [event]

    def _check_reboot(self, poll: RawPoll, observed_at: datetime) -> bool:
        raw = poll.varbinds.get(SYS_UPTIME_OID)
        current = _to_float(raw) if raw is not None else None
        if current is None:
            return False
        previous = self._uptime.get(poll.device_id)
        self._uptime[poll.device_id] = current
        return previous is not None and current < previous

    def _rate_row(
        self,
        poll: RawPoll,
        observed_at: datetime,
        spec: OidSpec,
        interface: str,
        current: float,
        oid: str,
        raw_value: str,
        rebooted: bool,
    ) -> NormalizedMetric:
        key = (poll.device_id, spec.metric, interface)
        previous = self._previous.get(key)
        self._previous[key] = _Sample(observed_at, current)

        unit = f"{spec.unit}_per_second"

        if previous is None:
            return self._row(poll, observed_at, spec.rate_metric, interface,
                             None, unit, "first_sample", oid, raw_value)

        elapsed = (observed_at - previous.observed_at).total_seconds()
        if elapsed <= 0 or elapsed > MAX_RATE_GAP_SECONDS:
            return self._row(poll, observed_at, spec.rate_metric, interface,
                             None, unit, "suspect", oid, raw_value)

        if rebooted:
            return self._row(poll, observed_at, spec.rate_metric, interface,
                             None, unit, "reset", oid, raw_value)

        delta = current - previous.value
        quality = "valid"

        if delta < 0:
            wrap = spec.wrap_at
            wrapped = (wrap + delta) if wrap else None
            if wrapped is not None and _plausible(wrapped / elapsed, spec):
                delta, quality = wrapped, "rollover"
            else:
                return self._row(poll, observed_at, spec.rate_metric, interface,
                                 None, unit, "reset", oid, raw_value)

        rate = delta / elapsed
        if not _plausible(rate, spec):
            return self._row(poll, observed_at, spec.rate_metric, interface,
                             None, unit, "suspect", oid, raw_value)

        return self._row(poll, observed_at, spec.rate_metric, interface,
                         rate, unit, quality, oid, raw_value)

    @staticmethod
    def _row(
        poll: RawPoll,
        observed_at: datetime,
        metric: str,
        interface: str,
        value: float | None,
        unit: str | None,
        quality: str,
        oid: str | None,
        raw_value: str | None,
    ) -> NormalizedMetric:
        return NormalizedMetric(
            device_id=poll.device_id,
            observed_at=observed_at,
            metric=metric,
            interface=interface,
            value=value,
            unit=unit,
            quality=quality,
            source="snmp",
            raw_oid=oid,
            raw_value=raw_value,
            collector=poll.collector,
        )


def _plausible(rate: float, spec: OidSpec) -> bool:
    if rate < 0:
        return False
    return spec.max_plausible_rate is None or rate <= spec.max_plausible_rate


def _to_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return None
