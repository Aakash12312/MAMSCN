"""Dataset loading and splitting.

Two things here that the original scripts did not do, and that change the
numbers more than any model choice:

1. The scaler is fitted on the training split alone. Fitting it on the whole
   dataset leaks test-set statistics into training, which flatters every
   score that follows.
2. Splits are stratified and held out. The original Isolation Forest script
   fitted on every row and then scored those same rows, so its reported
   accuracy described memorisation, not detection.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

DEFAULT_DATASET = Path("datasets/all_data (3).csv")
LABEL_CANDIDATES = ("class", "Class", "label", "Label")
NORMAL_LABEL = "normal"
RANDOM_STATE = 42


@dataclass
class Dataset:
    """Feature matrices and labels for one experiment."""
    X_train: np.ndarray
    X_val: np.ndarray
    X_test: np.ndarray
    y_train: np.ndarray          # 1 = attack, 0 = normal
    y_val: np.ndarray
    y_test: np.ndarray
    labels_train: np.ndarray     # original class strings
    labels_val: np.ndarray
    labels_test: np.ndarray
    feature_names: list[str]
    scaler: StandardScaler

    @property
    def n_features(self) -> int:
        return len(self.feature_names)


def find_label_column(frame: pd.DataFrame) -> str:
    for name in LABEL_CANDIDATES:
        if name in frame.columns:
            return name
    raise ValueError(
        f"no label column found; expected one of {LABEL_CANDIDATES}"
    )


def load_frame(path: Path | str = DEFAULT_DATASET) -> tuple[pd.DataFrame, str]:
    frame = pd.read_csv(path)
    return frame, find_label_column(frame)


def feature_columns(frame: pd.DataFrame, label_col: str) -> list[str]:
    """Numeric columns, with the label excluded explicitly.

    The original scripts relied on the label being non-numeric to keep it out
    of the features. That holds for this dataset and is pure luck: encode the
    label as an integer and it silently becomes a feature that predicts
    itself perfectly.
    """
    numeric = frame.select_dtypes(include=["number"]).columns.tolist()
    return [c for c in numeric if c != label_col]


def build(
    path: Path | str = DEFAULT_DATASET,
    test_size: float = 0.2,
    val_size: float = 0.2,
    random_state: int = RANDOM_STATE,
) -> Dataset:
    frame, label_col = load_frame(path)
    features = feature_columns(frame, label_col)

    X = frame[features].to_numpy(dtype=float)
    labels = frame[label_col].astype(str).to_numpy()
    y = (labels != NORMAL_LABEL).astype(int)

    X_rest, X_test, y_rest, y_test, lab_rest, lab_test = train_test_split(
        X, y, labels, test_size=test_size, random_state=random_state, stratify=labels
    )
    X_train, X_val, y_train, y_val, lab_train, lab_val = train_test_split(
        X_rest, y_rest, lab_rest,
        test_size=val_size / (1 - test_size),
        random_state=random_state, stratify=lab_rest,
    )

    # Fitted on training data only.
    scaler = StandardScaler().fit(X_train)

    return Dataset(
        X_train=scaler.transform(X_train),
        X_val=scaler.transform(X_val),
        X_test=scaler.transform(X_test),
        y_train=y_train, y_val=y_val, y_test=y_test,
        labels_train=lab_train, labels_val=lab_val, labels_test=lab_test,
        feature_names=features, scaler=scaler,
    )


def normal_only(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    """The rows a novelty detector should learn from."""
    return X[y == 0]
