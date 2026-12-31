---
doc_id: rb-interface-errors
title: Elevated interface errors
device_type: generic
vendor: any
scope: lab
revision: 1
status: synthetic
detectors: [error_rate]
---

# Elevated interface errors

## Symptoms

`interface.in_errors_per_sec` or `interface.out_errors_per_sec` sustained
above roughly 1 per second. Frequently accompanied by discards on the same
interface, and by increased latency or loss for hosts behind that port.

Inbound and outbound errors mean different things. Inbound errors are frames
this device received and could not accept: a receive-path problem, usually
physical. Outbound errors are frames it failed to transmit, which points more
often at the local interface or driver.

## Likely causes

1. Speed or duplex mismatch after a port, NIC or cable change. This is the
   most common cause and the cheapest to rule out.
2. Failing transceiver, damaged cable, or a connector seated badly.
3. Electrical interference on a copper run, or a run exceeding its length
   limit.
4. On a saturated link, errors can be a symptom of congestion rather than a
   cause: check utilization before assuming hardware.

## Checks

- Compute the error ratio, not just the rate: `in_errors` against
  `in_ucast_pkts` over the same window. Below about 0.01% is background on
  most links; a rate of 5/s on a busy port can be normal while 5/s on an idle
  port is not.
- Establish whether errors are inbound only or both directions.
- Compare `interface.speed` with the peer's configured speed.
- Check whether the counter rose steadily or in a step. A step at a known time
  usually ties to a change; a steady climb suggests a degrading physical link.
- Check neighbouring interfaces on the same device. Errors across many ports
  point at the device or its power, not at one cable.

## Do not

Do not replace hardware on cumulative counters alone. Interface error counters
are monotonic and include everything since the last reset, so a large absolute
value may predate the incident entirely. Correlate the *rate* with the incident
window.
