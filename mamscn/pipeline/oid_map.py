"""OID -> canonical metric mapping, per device type.

The old consumer carried a flat dict of OID -> ML feature name. That tied the
metric vocabulary to one interface index (".11") and to the model's feature
list. Here a mapping entry also records what kind of value it is, so the
normalizer knows whether to differentiate it, and what unit to label it with.
"""
from __future__ import annotations

from dataclasses import dataclass

COUNTER32_MAX = 2 ** 32
COUNTER64_MAX = 2 ** 64


@dataclass(frozen=True)
class OidSpec:
    metric: str            # canonical name, e.g. interface.in_errors
    kind: str              # 'counter32' | 'counter64' | 'gauge' | 'timeticks' | 'text'
    unit: str
    # For counters, the per-second metric produced by differentiating.
    rate_metric: str | None = None
    # Rates above this are treated as a counter reset rather than real traffic.
    max_plausible_rate: float | None = None

    @property
    def is_counter(self) -> bool:
        return self.kind in ("counter32", "counter64")

    @property
    def wrap_at(self) -> int | None:
        if self.kind == "counter32":
            return COUNTER32_MAX
        if self.kind == "counter64":
            return COUNTER64_MAX
        return None


# sysUpTime is polled for every device: a decrease means the box rebooted and
# all of its counters restarted, which is how we tell a reboot from a rollover.
SYS_UPTIME_OID = "1.3.6.1.2.1.1.3.0"

_IF_COUNTERS = {
    "10": ("interface.in_octets", "interface.in_octets_per_sec", 1.25e10),
    "16": ("interface.out_octets", "interface.out_octets_per_sec", 1.25e10),
    "11": ("interface.in_ucast_pkts", "interface.in_ucast_pkts_per_sec", 1.5e7),
    "17": ("interface.out_ucast_pkts", "interface.out_ucast_pkts_per_sec", 1.5e7),
    "12": ("interface.in_nucast_pkts", "interface.in_nucast_pkts_per_sec", 1.5e7),
    "18": ("interface.out_nucast_pkts", "interface.out_nucast_pkts_per_sec", 1.5e7),
    "13": ("interface.in_discards", "interface.in_discards_per_sec", 1.5e7),
    "19": ("interface.out_discards", "interface.out_discards_per_sec", 1.5e7),
    "14": ("interface.in_errors", "interface.in_errors_per_sec", 1.5e7),
    "20": ("interface.out_errors", "interface.out_errors_per_sec", 1.5e7),
}

_SCALAR_COUNTERS = {
    "1.3.6.1.2.1.6.10.0": "tcp.in_segs",
    "1.3.6.1.2.1.6.11.0": "tcp.out_segs",
    "1.3.6.1.2.1.6.12.0": "tcp.retrans_segs",
    "1.3.6.1.2.1.6.15.0": "tcp.out_rsts",
    "1.3.6.1.2.1.6.5.0": "tcp.active_opens",
    "1.3.6.1.2.1.6.6.0": "tcp.passive_opens",
    "1.3.6.1.2.1.6.8.0": "tcp.estab_resets",
    "1.3.6.1.2.1.7.1.0": "udp.in_datagrams",
    "1.3.6.1.2.1.7.2.0": "udp.no_ports",
    "1.3.6.1.2.1.7.3.0": "udp.in_errors",
    "1.3.6.1.2.1.7.4.0": "udp.out_datagrams",
    "1.3.6.1.2.1.4.3.0": "ip.in_receives",
    "1.3.6.1.2.1.4.5.0": "ip.in_addr_errors",
    "1.3.6.1.2.1.4.6.0": "ip.forw_datagrams",
    "1.3.6.1.2.1.4.8.0": "ip.in_discards",
    "1.3.6.1.2.1.4.9.0": "ip.in_delivers",
    "1.3.6.1.2.1.4.10.0": "ip.out_requests",
    "1.3.6.1.2.1.4.11.0": "ip.out_discards",
    "1.3.6.1.2.1.4.12.0": "ip.out_no_routes",
    "1.3.6.1.2.1.5.1.0": "icmp.in_msgs",
    "1.3.6.1.2.1.5.3.0": "icmp.in_dest_unreachs",
    "1.3.6.1.2.1.5.8.0": "icmp.in_echos",
    "1.3.6.1.2.1.5.14.0": "icmp.out_msgs",
    "1.3.6.1.2.1.5.21.0": "icmp.out_echo_reps",
    "1.3.6.1.2.1.5.23.0": "icmp.out_dest_unreachs",
}


def _build_generic() -> dict[str, OidSpec]:
    table: dict[str, OidSpec] = {
        SYS_UPTIME_OID: OidSpec("device.uptime", "timeticks", "centiseconds"),
        # ifOperStatus / ifAdminStatus are gauges: 1 = up, 2 = down.
        "1.3.6.1.2.1.2.2.1.8": OidSpec("interface.oper_status", "gauge", "state"),
        "1.3.6.1.2.1.2.2.1.7": OidSpec("interface.admin_status", "gauge", "state"),
        "1.3.6.1.2.1.2.2.1.5": OidSpec("interface.speed", "gauge", "bits_per_second"),
    }
    for oid, metric in _SCALAR_COUNTERS.items():
        table[oid] = OidSpec(metric, "counter32", "packets",
                             f"{metric}_per_sec", max_plausible_rate=1.5e7)
    return table


GENERIC: dict[str, OidSpec] = _build_generic()

# Device-type specific overlays go here, e.g. DEVICE_TYPES["cisco-ios"].
DEVICE_TYPES: dict[str, dict[str, OidSpec]] = {"generic": GENERIC}

_IF_PREFIX = "1.3.6.1.2.1.2.2.1."


def lookup(oid: str, device_type: str = "generic") -> tuple[OidSpec, str] | None:
    """Resolve an OID to (spec, interface_index).

    Interface OIDs carry the port index as the last sub-identifier, so
    1.3.6.1.2.1.2.2.1.10.11 is ifInOctets on interface 11 -- the index is data,
    not part of the metric name.
    """
    table = DEVICE_TYPES.get(device_type, GENERIC)
    if oid in table:
        return table[oid], "-"

    if oid.startswith(_IF_PREFIX):
        rest = oid[len(_IF_PREFIX):]
        column, _, index = rest.partition(".")
        if not index:
            return None
        if column in _IF_COUNTERS:
            metric, rate_metric, max_rate = _IF_COUNTERS[column]
            unit = "octets" if "octets" in metric else "packets"
            return OidSpec(metric, "counter32", unit, rate_metric, max_rate), index
        base = f"{_IF_PREFIX}{column}"
        if base in table:
            return table[base], index

    return None
