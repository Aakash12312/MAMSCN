"""Compare the rearchitected detector against the original and alternatives.

    python -m detection.benchmark

Claiming an improvement requires showing what it improved on, so the original
approach is reproduced here as a baseline rather than described: Isolation
Forest fitted on every row with contamination=0.05, thresholded at the -0.1
that the consumer hardcodes.

A supervised Random Forest is included as a ceiling, not a rival. It needs
labelled attacks of the kinds it will meet; the novelty detector does not.
That is the trade the numbers should be read against.
"""
from __future__ import annotations

import argparse
import json

import numpy as np
from sklearn.ensemble import IsolationForest, RandomForestClassifier
from sklearn.neighbors import LocalOutlierFactor
from sklearn.svm import OneClassSVM

from detection import data
from detection.anomaly import (
    NoveltyDetector,
    choose_threshold,
    evaluate,
    per_class_recall,
)

RANDOM_STATE = 42


def original_approach(ds: data.Dataset) -> dict:
    """What master does today: fit on everything, contamination 0.05,
    threshold -0.1."""
    model = IsolationForest(contamination=0.05, random_state=RANDOM_STATE)
    model.fit(np.vstack([ds.X_train, ds.X_val, ds.X_test]))   # as written
    scores = model.decision_function(ds.X_test)
    predictions = (scores < -0.1).astype(int)
    return {"scores": scores, "predictions": predictions}


def original_on_heldout(ds: data.Dataset) -> dict:
    """The same model, but scored only on data it was not fitted on.

    Separates two different mistakes: training on the wrong distribution, and
    evaluating on the training set.
    """
    model = IsolationForest(contamination=0.05, random_state=RANDOM_STATE)
    model.fit(ds.X_train)
    scores = model.decision_function(ds.X_test)
    return {"scores": scores, "predictions": (scores < -0.1).astype(int)}


def novelty(ds: data.Dataset, criterion: str = "f1") -> dict:
    detector = NoveltyDetector().fit(
        data.normal_only(ds.X_train, ds.y_train), ds.X_val, ds.y_val,
        criterion=criterion,
    )
    return {
        "scores": detector.score(ds.X_test),
        "predictions": detector.predict(ds.X_test),
        "threshold": detector.threshold.as_dict(),
    }


def one_class_svm(ds: data.Dataset) -> dict:
    model = OneClassSVM(kernel="rbf", gamma="scale", nu=0.05)
    model.fit(data.normal_only(ds.X_train, ds.y_train))
    val_scores = model.decision_function(ds.X_val)
    threshold = choose_threshold(val_scores, ds.y_val)
    scores = model.decision_function(ds.X_test)
    return {"scores": scores,
            "predictions": (scores < threshold.value).astype(int)}


def local_outlier_factor(ds: data.Dataset) -> dict:
    model = LocalOutlierFactor(n_neighbors=20, novelty=True)
    model.fit(data.normal_only(ds.X_train, ds.y_train))
    val_scores = model.decision_function(ds.X_val)
    threshold = choose_threshold(val_scores, ds.y_val)
    scores = model.decision_function(ds.X_test)
    return {"scores": scores,
            "predictions": (scores < threshold.value).astype(int)}


def supervised_ceiling(ds: data.Dataset) -> dict:
    """Not a competitor: it sees labelled attacks during training."""
    model = RandomForestClassifier(
        n_estimators=300, random_state=RANDOM_STATE, n_jobs=-1
    ).fit(ds.X_train, ds.y_train)
    probability = model.predict_proba(ds.X_test)[:, 1]
    return {"scores": -probability, "predictions": (probability >= 0.5).astype(int)}


METHODS = {
    "original (fit on all, thr -0.1)": original_approach,
    "original (held-out, thr -0.1)": original_on_heldout,
    "novelty IF (normal-only, tuned)": novelty,
    "one-class SVM (normal-only)": one_class_svm,
    "LOF (normal-only)": local_outlier_factor,
    "supervised RF (ceiling)": supervised_ceiling,
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark anomaly detectors")
    parser.add_argument("--dataset", default=str(data.DEFAULT_DATASET))
    parser.add_argument("--json", help="write full results here")
    args = parser.parse_args()

    ds = data.build(args.dataset)
    print(f"features {ds.n_features} | train {len(ds.y_train)} "
          f"(normal {int((ds.y_train == 0).sum())}) | "
          f"val {len(ds.y_val)} | test {len(ds.y_test)} "
          f"| test attack rate {ds.y_test.mean():.0%}\n")

    header = (f"{'method':34} {'ROC':>6} {'AP':>6} {'prec':>6} {'rec':>6} "
              f"{'F1':>6} {'FPR':>6}")
    print(header)
    print("-" * len(header))

    results: dict[str, dict] = {}
    for name, method in METHODS.items():
        out = method(ds)
        metrics = evaluate(out["scores"], out["predictions"], ds.y_test)
        results[name] = {
            "metrics": metrics,
            "per_class_recall": per_class_recall(out["predictions"],
                                                 ds.labels_test),
        }
        if "threshold" in out:
            results[name]["threshold"] = out["threshold"]
        print(f"{name:34} {metrics['roc_auc']:6.3f} "
              f"{metrics['average_precision']:6.3f} {metrics['precision']:6.3f} "
              f"{metrics['recall']:6.3f} {metrics['f1']:6.3f} "
              f"{metrics['false_positive_rate']:6.3f}")

    print("\nRecall by class for the novelty detector "
          "(normal = specificity):")
    for label, value in results["novelty IF (normal-only, tuned)"][
            "per_class_recall"].items():
        print(f"  {label:12} {value:.3f}")

    print("\nFPR is the share of normal traffic wrongly flagged. On this test "
          "split only 12% of rows are normal,")
    print("so precision looks generous; read FPR alongside it.")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(results, handle, indent=2)
        print(f"\nwrote {args.json}")


if __name__ == "__main__":
    main()
