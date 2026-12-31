"""Group symptoms into incidents.

Without this, one failing uplink produces a symptom per metric per interface
per device and an operator sees forty alerts for one fault. Correlation is
what makes the "has this already been investigated?" question answerable, and
therefore what keeps the phase-4 agent inside its budget.

Grouping is by device, time window and known topology:
  * symptoms on one device inside one window join one incident;
  * a neighbour's symptoms join it too, since a bad link shows on both ends;
  * the incident's root device is the one carrying the most severe signal, and
    on a tie the one with the most symptoms.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from .model import SEVERITY_ORDER, IncidentDraft, Symptom, worst

# Detectors that identify the fault rather than just its echo. The first of
# these present on the root device names the incident, so the title says
# "link down" and not "elevated tcp.out_rsts".
_PRIMARY_DETECTORS = (
    "missing_heartbeat",
    "link_down",
    "error_rate",
    "discard_rate",
    "high_utilization",
    "baseline_deviation",
)

_TITLES = {
    "missing_heartbeat": "Device unreachable",
    "link_down": "Interface down",
    "error_rate": "Elevated interface errors",
    "discard_rate": "Elevated interface discards",
    "high_utilization": "Link saturation",
    "baseline_deviation": "Metric outside baseline",
}


@dataclass(frozen=True)
class CorrelationConfig:
    # Symptoms starting within this of each other are treated as one event.
    window: timedelta = timedelta(minutes=10)
    # Join a neighbour's symptoms only when they overlap in time this closely.
    neighbour_window: timedelta = timedelta(minutes=5)


def _overlaps(a: Symptom, b: Symptom, slack: timedelta) -> bool:
    return a.started_at - slack <= b.last_seen_at and b.started_at - slack <= a.last_seen_at


def _primary(symptoms: list[Symptom]) -> Symptom:
    """The symptom that names the incident."""
    def rank(s: Symptom) -> tuple[int, int]:
        detector_rank = (
            len(_PRIMARY_DETECTORS) - _PRIMARY_DETECTORS.index(s.detector)
            if s.detector in _PRIMARY_DETECTORS else 0
        )
        return (SEVERITY_ORDER.get(s.severity, 0), detector_rank)

    return max(symptoms, key=rank)


def _cluster_by_time(symptoms: list[Symptom], window: timedelta) -> list[list[Symptom]]:
    """Split one device's symptoms into time-adjacent clusters."""
    clusters: list[list[Symptom]] = []
    for symptom in sorted(symptoms, key=lambda s: s.started_at):
        for cluster in clusters:
            if any(_overlaps(symptom, other, window) for other in cluster):
                cluster.append(symptom)
                break
        else:
            clusters.append([symptom])
    return clusters


def correlate(
    symptoms: list[Symptom],
    links: dict[str, set[str]] | None = None,
    config: CorrelationConfig | None = None,
) -> list[IncidentDraft]:
    """Turn symptoms into deduplicated incident drafts."""
    if not symptoms:
        return []
    config = config or CorrelationConfig()
    links = links or {}

    by_device: dict[str, list[Symptom]] = defaultdict(list)
    for symptom in symptoms:
        by_device[symptom.device_id].append(symptom)

    # One cluster per device per time window.
    clusters: list[list[Symptom]] = []
    for device_symptoms in by_device.values():
        clusters += _cluster_by_time(device_symptoms, config.window)

    merged = _merge_neighbours(clusters, links, config)

    drafts: list[IncidentDraft] = []
    for cluster in merged:
        primary = _primary(cluster)
        root = primary.device_id
        title = _TITLES.get(primary.detector, "Network anomaly")
        if primary.interface and primary.interface != "-":
            title = f"{title} on {root} {primary.interface}"
        else:
            title = f"{title} on {root}"

        affected = sorted({s.device_id for s in cluster})
        if len(affected) > 1:
            title += f" (+{len(affected) - 1} neighbour device(s))"

        drafts.append(
            IncidentDraft(
                device_id=root,
                title=title,
                severity=worst([s.severity for s in cluster]),
                # Stable across runs while the fault persists, so a re-run
                # updates the open incident instead of opening a second one.
                fingerprint=primary.fingerprint,
                symptoms=sorted(cluster, key=lambda s: s.started_at),
            )
        )
    return drafts


def _merge_neighbours(
    clusters: list[list[Symptom]],
    links: dict[str, set[str]],
    config: CorrelationConfig,
) -> list[list[Symptom]]:
    """Union clusters on topologically adjacent devices that overlap in time."""
    if not links:
        return clusters

    parent = list(range(len(clusters)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i, left in enumerate(clusters):
        for j in range(i + 1, len(clusters)):
            right = clusters[j]
            device_i, device_j = left[0].device_id, right[0].device_id
            if device_j not in links.get(device_i, set()):
                continue
            if any(
                _overlaps(a, b, config.neighbour_window)
                for a in left for b in right
            ):
                union(i, j)

    grouped: dict[int, list[Symptom]] = defaultdict(list)
    for index, cluster in enumerate(clusters):
        grouped[find(index)] += cluster
    return list(grouped.values())
