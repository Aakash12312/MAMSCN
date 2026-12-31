---
doc_id: rb-baseline-deviation
title: Unexplained traffic shift against baseline
device_type: generic
vendor: any
scope: lab
revision: 1
status: synthetic
detectors: [baseline_deviation]
---

# Unexplained traffic shift against baseline

## Symptoms

A rate metric sustained well outside its recent baseline, measured as a robust
z-score against the rolling median and median absolute deviation of the
preceding history. The detector fires at 6 sigma by default.

This detector is deliberately unspecific. It says a metric is behaving
unlike itself; it does not say why, and on its own it is a weaker signal than
any threshold rule.

## Likely causes

1. A real change in demand: new service, new host, changed schedule.
2. A fault elsewhere redistributing traffic onto this path.
3. A measurement artefact. Check this first:
   - a counter reset or device reboot producing a false rate;
   - a missed poll making the next interval's rate an average over a longer
     gap;
   - a baseline trained on too little history, or on a period that was itself
     abnormal.
4. Genuinely anomalous traffic, including scanning or a misconfigured host
   retransmitting.

## Checks

- Check sample quality across the window first. Readings marked `reset`,
  `rollover` or `suspect` are excluded from the baseline, but a cluster of
  them around the deviation suggests a measurement problem rather than a
  traffic one.
- Look at the baseline's own sample count. Fewer than about 20 usable samples
  is too little to judge against.
- Check whether the deviation is above or below the median. A sustained drop
  to near zero often means something stopped, which is as interesting as a
  spike.
- Correlate with threshold rules in the same window. A baseline deviation
  alongside a link down is explained by the link down; alone, it needs its own
  explanation.

## Do not

Do not report a baseline deviation as a cause. It is an observation that
something changed. Treat a deviation with no corroborating signal as
inconclusive rather than inventing a mechanism for it.
