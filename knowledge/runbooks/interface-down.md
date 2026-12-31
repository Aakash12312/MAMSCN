---
doc_id: rb-interface-down
title: Interface down or flapping
device_type: generic
vendor: any
scope: lab
revision: 1
status: synthetic
detectors: [link_down]
---

# Interface down or flapping

## Symptoms

`interface.oper_status` reads 2 (down) on consecutive polls while
`interface.admin_status` remains 1 (up): the port is enabled but the link is
not established. Flapping shows as oper_status alternating between 1 and 2
across adjacent polls.

A port that is administratively down (`admin_status` 2) is not a fault. It was
configured that way, and the detector does not raise it.

## Likely causes

1. Cable, connector or transceiver fault on either end.
2. The peer device rebooted, or its port was shut down.
3. Speed or duplex mismatch preventing autonegotiation from completing.
4. Power loss on the peer, for an access port feeding a single host.

## Checks

- Compare against the peer's `interface.oper_status` over the same window. A
  fault on one end only usually means a transceiver or cable; both ends down
  usually means the peer or its power.
- Check whether the device also reports `device.restarted` in the window. A
  reboot explains every counter on the box restarting at once.
- Look at how many times oper_status changed. Steady-down and rapid flapping
  have different causes: flapping points at a marginal physical link or
  autonegotiation, steady-down at a disconnection or a peer that is gone.
- Check `interface.speed` on both ends for a mismatch.

## Do not

Do not treat a single down sample as an outage. The detector requires the
condition to be sustained for exactly this reason, and a manual check should
hold to the same standard.

Do not replace hardware before confirming the peer end is up. Half of
single-ended link faults are the other device.
