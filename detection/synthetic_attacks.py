"""Inject synthetic attack traffic and check the detector catches it.

    python -m detection.synthetic_attacks

Replaces the old `test_synthetic_attack.py`, which loaded the superseded
pickles and wrote straight to MySQL. The capability is worth keeping: it is
the only check that exercises the detector on traffic that is not a row of
the dataset.

How the samples are built, because two earlier versions got it wrong and the
reasons are the useful part.

The first multiplied the *median* normal row and jittered all 34 features
independently. That destroys the correlations that make a row look normal, so
65% of the synthetic *controls* were flagged and the attack numbers were
measuring synthetic-ness.

The second started from a real normal row and multiplied the counters each
attack moves. Detection collapsed to 13%, and the reason is specific: in this
dataset the counters that separate attacks from normal are near zero in
normal traffic -- `ifInDiscards11` sits at 0 and rises to ~4,200 during every
attack capture. Multiplying zero leaves zero, so the synthetic attacks never
carried the signature at all.

So the deltas are *additive* and are measured from the data: for each attack
class, the difference between its median and the normal median, applied to a
real normal row with jitter. That produces traffic shaped like the family
without copying any row.
"""
from __future__ import annotations

import argparse

import numpy as np

from detection.artifact import load

RANDOM_STATE = 42
# Counters whose median moves less than this between normal and attack are
# left alone: they are noise, and shifting them only blurs the profile.
MIN_DELTA = 1e-9


def load_profiles(
    feature_names: list[str], dataset: str | None = None
) -> tuple[list[dict[str, float]], dict[str, dict[str, float]]]:
    """Real normal rows, and an additive delta profile per attack class."""
    from detection import data

    frame, label_col = data.load_frame(dataset or data.DEFAULT_DATASET)
    labels = frame[label_col].astype(str)
    values = frame[feature_names].astype(float)

    normal_median = values[labels == data.NORMAL_LABEL].median()
    rows = values[labels == data.NORMAL_LABEL].to_dict("records")

    profiles: dict[str, dict[str, float]] = {}
    for attack in sorted(set(labels) - {data.NORMAL_LABEL}):
        delta = values[labels == attack].median() - normal_median
        profiles[attack] = {
            name: float(amount) for name, amount in delta.items()
            if abs(amount) > MIN_DELTA
        }
    return rows, profiles


def synthesize(base: dict[str, float], profile: dict[str, float],
               jitter: float, rng: np.random.Generator) -> dict[str, float]:
    """A real normal row shifted toward an attack family, with jitter."""
    sample = dict(base)
    for name, amount in profile.items():
        if name not in sample:
            continue
        noise = 1.0 + rng.normal(0.0, jitter)
        sample[name] = max(0.0, sample[name] + amount * noise)
    return sample


def main() -> None:
    parser = argparse.ArgumentParser(description="Synthetic attack check")
    parser.add_argument("--per-profile", type=int, default=30)
    parser.add_argument("--jitter", type=float, default=0.25,
                        help="noise on each delta, as a fraction")
    parser.add_argument("--dataset", default=None)
    args = parser.parse_args()

    artifact = load()
    rng = np.random.default_rng(RANDOM_STATE)
    rows, profiles = load_profiles(artifact.feature_names, args.dataset)
    if len(rows) < args.per_profile:
        raise SystemExit("not enough normal rows in the dataset")

    print(f"detector trained {artifact.trained_at}, "
          f"threshold {artifact.threshold:.6f}")
    print(f"{len(rows)} real normal rows, {len(profiles)} attack profiles, "
          f"jitter {args.jitter:.0%}\n")
    print(f"{'profile':14} {'detected':>10} {'rate':>7} {'mean score':>11} "
          f"{'labelled as':>22}")
    print("-" * 68)

    detected = []
    for name, profile in profiles.items():
        picked = rng.choice(len(rows), args.per_profile, replace=False)
        results = artifact.assess(
            [synthesize(rows[i], profile, args.jitter, rng) for i in picked]
        )
        flagged = [r for r in results if r["is_anomaly"]]
        rate = len(flagged) / len(results)
        detected.append(rate)
        types = sorted({r["type"] for r in flagged if r["type"]})
        print(f"{name:14} {len(flagged):>4}/{len(results):<5} {rate:>7.0%} "
              f"{np.mean([r['score'] for r in results]):>11.4f} "
              f"{', '.join(types)[:22]:>22}")

    # Real normal rows, untouched. If these are flagged the detector is
    # alarming at everything and nothing above means anything.
    picked = rng.choice(len(rows), args.per_profile, replace=False)
    control = artifact.assess([rows[i] for i in picked])
    control_flagged = sum(r["is_anomaly"] for r in control)
    print("-" * 68)
    print(f"{'control (real normal)':14} {control_flagged:>3}/{len(control):<5} "
          f"{control_flagged / len(control):>7.0%}")

    print(f"\nmean detection across profiles: {np.mean(detected):.0%}")
    print("Profiles are additive shifts measured from this dataset, applied "
          "to real normal\nrows. They test generalisation beyond memorised "
          "rows, not against real attacks.")


if __name__ == "__main__":
    main()
