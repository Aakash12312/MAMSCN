"""Attack-type classifier.

Division of labour: the novelty detector decides *whether* a sample is
anomalous, having seen only normal traffic; this classifier decides *what
kind* of attack it looks like, and is only ever asked about samples the
detector already flagged.

That ordering matters. The classifier is supervised, so it can only name
attack types it was trained on — point it at genuinely novel traffic and it
will still return one of its eight labels with no way to say "something
else". Keeping it behind the detector means an unfamiliar attack is still
caught as an anomaly even when its label is wrong.
"""
from __future__ import annotations

import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import classification_report
from sklearn.preprocessing import LabelEncoder

RANDOM_STATE = 42


def train_classifier(
    X_train: np.ndarray,
    labels_train: np.ndarray,
    normal_label: str = "normal",
) -> tuple[RandomForestClassifier, LabelEncoder]:
    """Fit on attack rows only.

    Normal traffic is excluded: the classifier never sees a sample the
    detector has not already flagged, so a 'normal' class would only give it
    a way to overrule the detector it sits behind.
    """
    mask = labels_train != normal_label
    encoder = LabelEncoder().fit(labels_train[mask])
    model = RandomForestClassifier(
        n_estimators=300, random_state=RANDOM_STATE, n_jobs=-1,
        class_weight="balanced_subsample",
    ).fit(X_train[mask], encoder.transform(labels_train[mask]))
    return model, encoder


def evaluate_classifier(
    model: RandomForestClassifier,
    encoder: LabelEncoder,
    X_test: np.ndarray,
    labels_test: np.ndarray,
    normal_label: str = "normal",
) -> dict:
    """Scored on attack rows only, matching how it is used."""
    mask = labels_test != normal_label
    if not mask.any():
        return {}
    predicted = encoder.inverse_transform(model.predict(X_test[mask]))
    truth = labels_test[mask]
    report = classification_report(truth, predicted, output_dict=True,
                                   zero_division=0)
    return {
        "accuracy": round(float((predicted == truth).mean()), 4),
        "macro_f1": round(float(report["macro avg"]["f1-score"]), 4),
        "per_class_f1": {
            label: round(float(values["f1-score"]), 4)
            for label, values in report.items()
            if isinstance(values, dict) and label not in
            ("accuracy", "macro avg", "weighted avg")
        },
    }
