"""The saved detector, and how it is written and read.

This lives in its own module on purpose. Pickle stores a class by the name of
the module that defines it, and a module run with `python -m` is named
`__main__` -- so a dataclass defined in the training script is saved as
`__main__.Artifact` and cannot be loaded by anything else. The API hit exactly
that: "Can't get attribute 'Artifact' on module 'uvicorn.__main__'".

Defined here, it is always `detection.artifact.Artifact`, whoever loads it.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import joblib
import numpy as np

ARTIFACT_DIR = Path("models")
ARTIFACT_NAME = "anomaly_detector.joblib"
ARTIFACT_VERSION = 3


@dataclass
class Artifact:
    """Everything needed to score a sample, and to know what it is.

    The threshold travels with the model. Previously the model was one pickle
    and the threshold was a constant in the consumer, so the number deciding
    what counted as an anomaly could drift from the scores it was judging --
    and did: the shipped -0.1 was below the lowest score the shipped model
    could produce, so nothing was ever flagged.
    """
    version: int
    model: Any
    scaler: Any
    feature_names: list[str]
    threshold: float
    threshold_criterion: str
    trained_at: str
    metrics: dict[str, float] = field(default_factory=dict)
    per_class_recall: dict[str, float] = field(default_factory=dict)
    training_rows: int = 0
    sklearn_version: str = ""
    python_version: str = ""
    notes: str = ""
    # Optional: names the attack type of samples the detector flagged.
    classifier: Any = None
    label_encoder: Any = None
    classifier_metrics: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        """Everything except the estimators -- safe to serve as JSON."""
        return {k: v for k, v in asdict(self).items()
                if k not in ("model", "scaler", "classifier", "label_encoder")}

    # ------------------------------------------------------------ scoring
    def score(self, X: np.ndarray) -> np.ndarray:
        """Higher means more normal."""
        return self.model.decision_function(self.scaler.transform(X))

    def predict(self, X: np.ndarray) -> np.ndarray:
        """1 = anomaly."""
        return (self.score(X) < self.threshold).astype(int)

    def classify(self, X: np.ndarray) -> list[str | None]:
        """Attack type per row, or None when no classifier is present."""
        if self.classifier is None or self.label_encoder is None:
            return [None] * len(X)
        encoded = self.classifier.predict(self.scaler.transform(X))
        return [str(v) for v in self.label_encoder.inverse_transform(encoded)]

    def assess(self, rows: list[dict[str, float]]) -> list[dict[str, Any]]:
        """Score, decide, and label in one call.

        The consumer used to do this itself: align features, scale, score,
        compare against a constant it held, then scale again for a second
        model. Every one of those steps was a chance for the serving code to
        drift from the trained model, and one of them did.
        """
        import pandas as pd

        frame = pd.DataFrame(rows).reindex(columns=self.feature_names,
                                           fill_value=0.0)
        X = frame.to_numpy(dtype=float)
        scores = self.score(X)
        flags = scores < self.threshold

        types: list[str | None] = [None] * len(rows)
        if flags.any():
            named = self.classify(X[flags])
            for position, name in zip(np.flatnonzero(flags), named):
                types[int(position)] = name

        return [
            {"score": float(score), "is_anomaly": bool(flag),
             "flag": "Anomaly" if flag else "Normal", "type": attack_type}
            for score, flag, attack_type in zip(scores, flags, types)
        ]

    def score_rows(self, rows: list[dict[str, float]]) -> np.ndarray:
        """Score raw feature dicts, aligned to this artifact's feature order.

        Alignment is the artifact's job, not the caller's: a consumer that
        builds its feature vector in a different order gets silently wrong
        scores, with no error anywhere.
        """
        import pandas as pd

        frame = pd.DataFrame(rows).reindex(columns=self.feature_names,
                                           fill_value=0.0)
        return self.score(frame.to_numpy(dtype=float))


def save(artifact: Artifact, directory: Path | str = ARTIFACT_DIR) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ARTIFACT_NAME
    joblib.dump(artifact, path)
    # A readable sidecar, so the metrics can be reviewed without unpickling.
    with open(directory / "anomaly_detector.json", "w", encoding="utf-8") as handle:
        json.dump(artifact.summary(), handle, indent=2)
    return path


def load(directory: Path | str = ARTIFACT_DIR) -> Artifact:
    path = Path(directory) / ARTIFACT_NAME
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Train it first: python -m detection.train"
        )
    artifact = joblib.load(path)
    if getattr(artifact, "version", 0) != ARTIFACT_VERSION:
        raise ValueError(
            f"artifact version {getattr(artifact, 'version', '?')} does not "
            f"match expected {ARTIFACT_VERSION}; retrain"
        )
    return artifact
