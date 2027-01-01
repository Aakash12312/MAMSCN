"""Train the detector and save a self-describing artifact.

    python -m detection.train
    python -m detection.train --criterion fpr --target-fpr 0.01

The artifact carries its own threshold, feature order, metrics and versions.
The previous setup saved a bare model and a scaler, and the serving code
carried a hardcoded threshold in a separate file -- so the number that
decided what counted as an anomaly was not stored with the model that
produced the scores, and could drift from it silently. It had: the shipped
threshold of -0.1 is below the minimum score the shipped model can produce,
so nothing was ever flagged.
"""
from __future__ import annotations

import argparse
import platform
from datetime import datetime, timezone
from pathlib import Path

import sklearn

from detection import data
from detection.anomaly import NoveltyDetector, evaluate, per_class_recall
from detection.artifact import ARTIFACT_VERSION, Artifact, save
from detection.classify import evaluate_classifier, train_classifier

def train(
    dataset_path: str | Path = data.DEFAULT_DATASET,
    criterion: str = "f1",
    target_fpr: float = 0.05,
) -> tuple[Artifact, data.Dataset]:
    ds = data.build(dataset_path)
    X_normal = data.normal_only(ds.X_train, ds.y_train)

    detector = NoveltyDetector().fit(
        X_normal, ds.X_val, ds.y_val, criterion=criterion, target_fpr=target_fpr
    )

    scores = detector.score(ds.X_test)
    predictions = detector.predict(ds.X_test)
    metrics = evaluate(scores, predictions, ds.y_test)

    classifier, encoder = train_classifier(ds.X_train, ds.labels_train)
    classifier_metrics = evaluate_classifier(classifier, encoder,
                                             ds.X_test, ds.labels_test)

    artifact = Artifact(
        version=ARTIFACT_VERSION,
        model=detector.model,
        scaler=ds.scaler,
        feature_names=ds.feature_names,
        threshold=float(detector.threshold.value),
        threshold_criterion=detector.threshold.criterion,
        trained_at=datetime.now(timezone.utc).isoformat(),
        metrics={k: round(v, 4) for k, v in metrics.items()},
        per_class_recall={k: round(v, 4)
                          for k, v in per_class_recall(predictions,
                                                       ds.labels_test).items()},
        training_rows=int(len(X_normal)),
        sklearn_version=sklearn.__version__,
        python_version=platform.python_version(),
        notes=("Isolation Forest fitted on normal traffic only; the threshold "
               "is chosen on a validation split, not hardcoded. A supervised "
               "classifier names the attack type of flagged samples only."),
        classifier=classifier,
        label_encoder=encoder,
        classifier_metrics=classifier_metrics,
    )
    return artifact, ds


def main() -> None:
    parser = argparse.ArgumentParser(description="Train the anomaly detector")
    parser.add_argument("--dataset", default=str(data.DEFAULT_DATASET))
    parser.add_argument("--criterion", choices=["f1", "fpr"], default="f1",
                        help="f1 maximizes F1; fpr maximizes recall while "
                             "keeping false positives under --target-fpr")
    parser.add_argument("--target-fpr", type=float, default=0.05)
    args = parser.parse_args()

    artifact, _ = train(args.dataset, args.criterion, args.target_fpr)
    path = save(artifact)

    print(f"trained on {artifact.training_rows} normal samples, "
          f"{len(artifact.feature_names)} features")
    print(f"threshold {artifact.threshold:.6f} "
          f"(criterion: {artifact.threshold_criterion})")
    print("\nheld-out test metrics:")
    for key, value in artifact.metrics.items():
        print(f"  {key:22} {value}")
    print("\nrecall by class (normal = specificity):")
    for key, value in artifact.per_class_recall.items():
        print(f"  {key:12} {value}")
    if artifact.classifier_metrics:
        print(f"\nattack-type classifier (flagged samples only): "
              f"accuracy {artifact.classifier_metrics['accuracy']}, "
              f"macro F1 {artifact.classifier_metrics['macro_f1']}")
    print(f"\nsaved {path}")


if __name__ == "__main__":
    main()
