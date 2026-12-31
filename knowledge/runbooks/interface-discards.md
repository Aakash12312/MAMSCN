---
doc_id: rb-interface-discards
title: Interface discards and buffer exhaustion
device_type: generic
vendor: any
scope: lab
revision: 1
status: synthetic
detectors: [discard_rate]
---

# Interface discards and buffer exhaustion

## Symptoms

`interface.in_discards_per_sec` or `interface.out_discards_per_sec` sustained
above roughly 1 per second, with interface errors near zero.

Discards are not errors. A discarded frame arrived intact and was dropped by
the device anyway, usually because a queue was full or a policy rejected it.
Errors mean the frame was malformed or unreadable. Confusing the two sends an
investigation at the cabling when the real problem is congestion.

## Likely causes

1. Output queue exhaustion: traffic arriving faster than the egress port can
   send it. Classic on a speed step-down, such as a 10G uplink feeding a 1G
   access port.
2. Microbursts. Traffic that looks modest when averaged over a polling
   interval can still overrun a buffer for a few milliseconds. SNMP polling
   every 10 seconds cannot see these directly; discards may be the only
   evidence.
3. Input queue drops from the device being unable to process the rate.
4. Policy drops: ACLs, storm control, or rate limiting. These are intentional
   and will not correlate with utilization.

## Checks

- Check egress utilization on the same interface in the same window. Output
  discards with high utilization is congestion; output discards with low
  utilization suggests microbursts or policy.
- Compare the interface speed against the speed of the port the traffic
  arrives from. A step-down is a structural cause that recurs.
- Confirm errors are near zero. Discards plus errors together is a different
  problem: treat it as a physical fault first.
- Check whether discards are inbound or outbound; they have different causes.

## Do not

Do not raise a congestion incident for discards that correlate with a policy
change rather than with traffic. Intentional drops look identical in the
counter.
