---
doc_id: inc-2026-021
title: Apparent device outage was an SNMP credential change
device_type: generic
vendor: any
scope: lab
revision: 1
status: synthetic
detectors: [missing_heartbeat]
resolution: monitoring credentials corrected; no outage occurred
---

# Incident 2026-021: apparent device outage was an SNMP credential change

## Reported

Monitoring raised a critical unreachable incident for an access switch. No
users reported a problem.

## Observed

- Every poll of the switch failed for 40 minutes; `device.reachable` was
  `unavailable` throughout.
- No other device went unavailable in the same window, so the collector was
  working.
- The neighbouring distribution switch continued to report its link to this
  device as up, with `interface.in_octets_per_sec` at normal levels for the
  time of day.
- Traffic through the device never stopped.

## Reasoning

The neighbour's view was decisive. A device that is down does not keep passing
traffic, and the uplink counters showed normal throughput for the entire
window. That reduced the possibilities to the management path or the SNMP
agent itself.

## Cause

The device's SNMP community string had been changed during unrelated
maintenance. The monitoring configuration was not updated. The device was
healthy for the whole incident.

## Resolution

Monitoring credentials corrected. Polling resumed with no gap in device
function at any point.

## Notes for similar incidents

"Unreachable" means the poll failed, not that the device is down. The
neighbour's traffic counters are the cheapest way to tell those apart, and
they are available without touching the affected device. An incident that
affects exactly one device while its neighbours see it working is far more
likely to be a monitoring fault than an outage.
