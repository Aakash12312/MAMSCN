---
doc_id: rb-link-saturation
title: Link saturation
device_type: generic
vendor: any
scope: lab
revision: 1
status: synthetic
detectors: [high_utilization]
---

# Link saturation

## Symptoms

`interface.in_octets_per_sec` or `interface.out_octets_per_sec` sustained
above 90% of `interface.speed` divided by 8. Often with output discards on the
same interface and raised latency for anything behind it.

Utilization is only meaningful against a known port speed. If
`interface.speed` is unavailable the detector reports nothing rather than
guessing, because a rate that saturates a 1G port is unremarkable on a 10G
one.

## Likely causes

1. Genuine demand: a backup window, a large transfer, a replication job.
   Usually recurs on a schedule.
2. Traffic displaced onto this link by a failure elsewhere, such as a failed
   redundant path. Check neighbours for a link that went down at the same
   time.
3. A loop or broadcast storm. Look for non-unicast packet rates rising out of
   proportion to octets.
4. A misreported `interface.speed`, which makes a healthy link appear
   saturated. Suspect this when utilization sits implausibly near 100% with no
   discards at all.

## Checks

- Compare against the same hour on previous days. Scheduled load looks like a
  repeating shape; an incident does not.
- Check whether the peak is inbound, outbound or both. One direction suggests
  a transfer; both suggests a loop or a routing change.
- Check `interface.in_nucast_pkts_per_sec`. A sharp rise in non-unicast
  traffic alongside saturation is the signature of a broadcast storm.
- Check whether a neighbouring link went down in the same window, pushing its
  traffic here.

## Do not

Do not conclude saturation from a single polling interval. A counter rate
averaged across a poll gap can be distorted by a missed poll or a counter
reset; check the sample quality before acting.
