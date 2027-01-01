"""Isolation Forest as a novelty detector.

The architectural change from the original script is what it is trained on.

Isolation Forest isolates points that are easy to separate from the rest of
the data. That only means "anomalous" if anomalies are rare in the training
set. In this dataset they are not: 4,398 of 4,998 rows are attacks, 88%. The
original script fitted on all of it with `contamination=0.05`, so the forest
learned that attack traffic is the norm and that 5% of it is odd -- and then
scored the very rows it had been fitted on.

Here the forest is fitted on normal traffic only. Anything unlike normal
scores low, which is the question actually being asked. `contamination` is
irrelevant in that setup and is left at 'auto'; the decision threshold is
chosen on a validation split instead of being hardcoded.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.metrics import (
    average_precision_score,
    precision_recall_fscore_support,
    roc_auc_score,
)

RANDOM_STATE = 42


@dataclass
class Threshold:
    """A decision threshold and why it was chosen."""
    value: float
    criterion: str
    val_f1: float
    val_precision: float
    val_recall: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "value": float(self.value),
            "criterion": self.criterion,
            "val_f1": round(self.val_f1, 4),
            "val_precision": round(self.val_precision, 4),
            "val_recall": round(self.val_recall, 4),
        }


def choose_threshold(
    scores: np.ndarray, y_true: np.ndarray, criterion: str = "f1",
    target_fpr: float = 0.05,
) -> Threshold:
    """Pick the score below which a sample is called an anomaly.

    Lower Isolation Forest scores mean more anomalous, so the rule is
    `score < threshold`.

    'f1' maximizes F1 on the validation split. 'fpr' instead accepts the
    highest recall available while keeping false positives on normal traffic
    under `target_fpr` -- the right choice when an operator has to read every
    alert, which is the situation this project is actually in.
    """
    candidates = np.unique(scores)
    if candidates.size > 500:
        candidates = np.quantile(scores, np.linspace(0, 1, 500))

    best: Threshold | None = None
    for value in candidates:
        predicted = (scores < value).astype(int)
        if predicted.sum() == 0:
            continue
        precision, recall, f1, _ = precision_recall_fscore_support(
            y_true, predicted, average="binary", zero_division=0
        )
        if criterion == "fpr":
            normals = y_true == 0
            fpr = (predicted[normals] == 1).mean() if normals.any() else 1.0
            if fpr > target_fpr:
                continue
            score_to_beat = recall
        else:
            score_to_beat = f1

        if best is None or score_to_beat > _key(best, criterion):
            best = Threshold(float(value), criterion, f1, precision, recall)

    if best is None:
        # Nothing satisfied the constraint; fall back to the median score so
        # the model still produces a decision rather than silently failing.
        return Threshold(float(np.median(scores)), f"{criterion}-fallback",
                         0.0, 0.0, 0.0)
    return best


def _key(threshold: Threshold, criterion: str) -> float:
    return threshold.val_recall if criterion == "fpr" else threshold.val_f1


@dataclass
class NoveltyDetector:
    """Isolation Forest fitted on normal traffic, with a tuned threshold."""
    n_estimators: int = 300
    max_samples: str | int = "auto"
    random_state: int = RANDOM_STATE
    model: IsolationForest | None = None
    threshold: Threshold | None = None
    feature_names: list[str] = field(default_factory=list)

    def fit(
        self,
        X_normal: np.ndarray,
        X_val: np.ndarray,
        y_val: np.ndarray,
        criterion: str = "f1",
        target_fpr: float = 0.05,
    ) -> "NoveltyDetector":
        self.model = IsolationForest(
            n_estimators=self.n_estimators,
            max_samples=self.max_samples,
            # Meaningless when fitting on normal data only: there is nothing
            # to contaminate. The threshold does this job instead.
            contamination="auto",
            random_state=self.random_state,
            n_jobs=-1,
        ).fit(X_normal)
        self.threshold = choose_threshold(
            self.score(X_val), y_val, criterion=criterion, target_fpr=target_fpr
        )
        return self

    def score(self, X: np.ndarray) -> np.ndarray:
        """Higher means more normal."""
        if self.model is None:
            raise RuntimeError("detector is not fitted")
        return self.model.decision_function(X)

    def predict(self, X: np.ndarray) -> np.ndarray:
        """1 = anomaly."""
        if self.threshold is None:
            raise RuntimeError("detector has no threshold")
        return (self.score(X) < self.threshold.value).astype(int)


def evaluate(scores: np.ndarray, predictions: np.ndarray,
             y_true: np.ndarray) -> dict[str, float]:
    """Threshold-free and threshold-dependent numbers side by side.

    ROC AUC and average precision judge the ranking, so they survive a badly
    chosen threshold. Precision, recall and F1 judge the decision actually
    made. Reporting only the second set hides whether a poor result is the
    model or the cutoff.
    """
    precision, recall, f1, _ = precision_recall_fscore_support(
        y_true, predictions, average="binary", zero_division=0
    )
    normals = y_true == 0
    # Anomaly score: higher means more anomalous, for the ranking metrics.
    ranking = -scores
    return {
        "roc_auc": float(roc_auc_score(y_true, ranking)),
        "average_precision": float(average_precision_score(y_true, ranking)),
        "precision": float(precision),
        "recall": float(recall),
        "f1": float(f1),
        "false_positive_rate": float((predictions[normals] == 1).mean())
                               if normals.any() else float("nan"),
        "flagged_rate": float(predictions.mean()),
    }


def per_class_recall(predictions: np.ndarray,
                     labels: np.ndarray) -> dict[str, float]:
    """Recall per attack type.

    An aggregate recall can hide a detector that catches floods and misses
    every slow attack -- which is the failure that matters operationally.
    """
    out: dict[str, float] = {}
    for label in sorted(set(labels)):
        mask = labels == label
        if label == "normal":
            out[label] = float((predictions[mask] == 0).mean())   # specificity
        else:
            out[label] = float((predictions[mask] == 1).mean())
    return out
