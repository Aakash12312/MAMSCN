---
doc_id: inc-2026-033
title: Link saturation caused by a failure on the redundant path
device_type: generic
vendor: any
scope: lab
revision: 1
status: synthetic
detectors: [high_utilization, link_down, discard_rate]
resolution: failed redundant link repaired
---

# Incident 2026-033: link saturation caused by a failure on the redundant path

## Reported

Monitoring raised saturation on a distribution uplink, with output discards on
the same interface. Intermittent slowness reported across several subnets.

## Observed

- `interface.out_octets_per_sec` on the uplink sustained above 95% of a 1 Gb/s
  port for roughly 25 minutes.
- `interface.out_discards_per_sec` rose in step with utilization; errors
  remained at zero.
- A second uplink on a neighbouring device had gone down four minutes before
  the saturation began.
- Traffic on the saturated link stepped up rather than ramping, and the step
  size approximately matched the traffic the failed link had been carrying.

## Reasoning

Discards without errors indicated congestion rather than a physical fault. The
timing and the shape of the increase did the rest: a step, not a ramp,
beginning shortly after a redundant path failed, of about the magnitude that
path had been carrying. The saturation was a consequence, not the fault.

## Cause

A failed redundant link caused all traffic to converge on a single 1 Gb/s
uplink that could not carry the combined load.

## Resolution

The failed link was repaired and traffic rebalanced. Utilization returned to
about 45% and discards stopped.

## Notes for similar incidents

The most severe-looking symptom was not the fault. Correlating across
neighbouring devices is what found the link down, which was the smaller signal
and the actual cause. When saturation begins as a step rather than a ramp,
look for something that failed just before it.
