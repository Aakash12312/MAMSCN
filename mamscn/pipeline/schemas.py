"""Wire and storage schemas shared by collectors, pipeline and detection."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any

SCHEMA_VERSION = 1


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_event_id() -> str:
    return str(uuid.uuid4())


@dataclass
class RawPoll:
    """What a collector publishes to Kafka: one poll of one device.

    `varbinds` maps OID -> raw string value. `error` is set instead when the
    poll failed; a failed poll is published, never silently dropped, so the
    pipeline can record the gap as 'unavailable' rather than as zero.
    """
    device_id: str
    hostname: str
    address: str
    device_type: str
    collector: str
    polled_at: str                      # ISO-8601, UTC
    varbinds: dict[str, str] = field(default_factory=dict)
    error: str | None = None
    poll_id: str = field(default_factory=new_event_id)
    schema_version: int = SCHEMA_VERSION

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, payload: dict[str, Any]) -> "RawPoll":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in payload.items() if k in known})


@dataclass
class NormalizedMetric:
    """One row destined for the `metrics` table."""
    device_id: str
    observed_at: datetime
    metric: str
    interface: str = "-"
    value: float | None = None
    unit: str | None = None
    quality: str = "valid"              # see metrics_quality_ck in 001_init.sql
    source: str = "snmp"
    raw_oid: str | None = None
    raw_value: str | None = None
    collector: str | None = None


@dataclass
class NormalizedEvent:
    """One row destined for the `events` table (poll failures, syslog, probes)."""
    device_id: str
    observed_at: datetime
    kind: str
    source: str = "snmp"
    severity: str = "info"
    message: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
