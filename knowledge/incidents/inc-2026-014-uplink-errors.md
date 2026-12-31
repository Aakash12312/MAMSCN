---
doc_id: inc-2026-014
title: Slow server traced to uplink transceiver
device_type: generic
vendor: any
scope: lab
revision: 1
status: synthetic
detectors: [error_rate, baseline_deviation]
resolution: transceiver replaced
---

# Incident 2026-014: slow server traced to uplink transceiver

## Reported

Users reported a file server had become slow during the morning. No change had
been made to the server.

## Observed

- Server CPU and memory sat within their normal baseline for the whole window.
- Probe latency to the server rose from about 12 ms to about 180 ms; loss rose
  from 0.2% to 9%.
- The access switch's uplink interface showed `interface.in_errors_per_sec`
  rising from near zero to roughly 40/s over two hours.
- Two other hosts behind the same uplink showed the same latency pattern. A
  host on a different uplink did not.

## Reasoning

The server's own metrics ruled out the server. The shared pattern across hosts
behind one uplink, and the absence of it elsewhere, located the fault at the
uplink rather than at any host. The error rate climbed steadily rather than
stepping, which pointed at a degrading physical link rather than at a
configuration change.

## Cause

A failing SFP transceiver on the switch end of the uplink. Errors were
inbound-only at the switch, consistent with a receive-path fault.

## Resolution

Transceiver replaced. Error rate returned to near zero within one polling
interval; latency and loss recovered immediately.

## Notes for similar incidents

The server was the thing reported, and the server was fine. Checking whether
other hosts shared the symptom is what moved the investigation off the
reported host and onto the shared path. A steady climb rather than a step is
the detail that distinguished hardware degradation from a change.
