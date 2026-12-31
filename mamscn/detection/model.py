"""Detection data types.

Kept free of I/O so the rules and the correlator can be tested without Kafka
or a database.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterator

SEVERITY_ORDER = {"info": 0, "warning": 1, "critical": 2}


def worst(severities: list[str]) -> str:
    return max(severities, key=lambda s: SEVERITY_ORDER.get(s, 0), default="info")


@dataclass(frozen=True)
class Point:
    observed_at: datetime
    value: float | None
    quality: str = "valid"

    @property
    def usable(self) -> bool:
        """Only a valid reading is evidence. 'unavailable' is a known gap."""
        return self.quality == "valid" and self.value is not None


@dataclass
class Series:
    """One metric on one interface of one device, in time order."""
    device_id: str
    metric: str
    interface: str
    points: list[Point] = field(default_factory=list)

    def __iter__(self) -> Iterator[Point]:
        return iter(self.points)

    def __len__(self) -> int:
        return len(self.points)

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.device_id, self.metric, self.interface)

    def values(self) -> list[float]:
        return [p.value for p in self.points if p.usable]      # type: ignore[misc]


@dataclass
class Symptom:
    """One detector firing on one series over one time range.

    A symptom is not an alert. Symptoms are grouped into incidents first, so
    one fault does not page an operator once per metric.
    """
    device_id: str
    detector: str
    summary: str
    started_at: datetime
    last_seen_at: datetime
    severity: str = "warning"
    metric: str | None = None
    interface: str = "-"
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        return f"{self.device_id}|{self.detector}|{self.metric or '-'}|{self.interface}"


@dataclass
class IncidentDraft:
    """A correlated group of symptoms, before it is written to the database."""
    device_id: str
    title: str
    severity: str
    fingerprint: str
    symptoms: list[Symptom]

    @property
    def started_at(self) -> datetime:
        return min(s.started_at for s in self.symptoms)

    @property
    def last_seen_at(self) -> datetime:
        return max(s.last_seen_at for s in self.symptoms)
