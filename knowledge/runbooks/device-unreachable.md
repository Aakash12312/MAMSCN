---
doc_id: rb-device-unreachable
title: Device unreachable versus SNMP agent failure
device_type: generic
vendor: any
scope: lab
revision: 1
status: synthetic
detectors: [missing_heartbeat]
---

# Device unreachable versus SNMP agent failure

## Symptoms

No successful poll of a device for longer than the heartbeat timeout.
`device.reachable` carries `quality='unavailable'` with a NULL value for
consecutive polls.

The value is NULL, not zero, and this distinction is the point. A failed poll
means we do not know the device's state. Recording it as zero would assert
that traffic stopped, which is a different and much stronger claim.

## Likely causes

A device that stopped answering SNMP has not necessarily stopped forwarding
traffic. Separate these before declaring an outage:

1. The device is down or has lost power. Everything behind it is affected.
2. The path to the device is down, but the device is fine. The collector
   cannot reach it; users on the far side may be unaffected.
3. The SNMP agent stopped, or its credentials, community string or ACL
   changed. The device forwards traffic perfectly and is invisible to
   monitoring.
4. The collector itself failed, or lost its route. Check whether *other*
   devices went unreachable in the same window.

## Checks

- Count how many devices went unavailable simultaneously. One device points
  at that device; many at once points at the collector or a shared path.
- Check the neighbours. If a neighbouring device still reports its link to
  this one as up, the device is probably forwarding and the fault is in SNMP
  or in the management path.
- Check the last successful poll time and what the final reading said. A
  device that reported rising errors before going silent tells a different
  story from one that vanished cleanly.
- Check for a `device.restarted` event just before or after the gap.

## Do not

Do not report "the device is down" when the evidence only supports "the device
stopped answering SNMP." State which one the data supports; they lead to
different actions.
