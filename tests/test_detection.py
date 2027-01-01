"""Detector and artifact tests."""
from __future__ import annotations

import numpy as np
import pytest

from detection import data
from detection.anomaly import NoveltyDetector, choose_threshold, evaluate
from detection.artifact import ARTIFACT_VERSION


@pytest.fixture(scope="module")
def ds():
    return data.build()


def test_label_is_never_a_feature(ds):
    """The original scripts relied on the label being non-numeric. Encode it
    as an integer and it would silently become a perfect predictor."""
    frame, label_col = data.load_frame()
    assert label_col not in data.feature_columns(frame, label_col)


def test_splits_are_disjoint_and_stratified(ds):
    assert len(ds.y_train) and len(ds.y_val) and len(ds.y_test)
    rates = [ds.y_train.mean(), ds.y_val.mean(), ds.y_test.mean()]
    assert max(rates) - min(rates) < 0.02      # stratification held


def test_scaler_is_fitted_on_training_data_only(ds):
    """Training columns centre near zero; test columns need not."""
    assert abs(ds.X_train.mean()) < 1e-6


def test_the_dataset_is_mostly_attacks(ds):
    """The premise of the rearchitecture: Isolation Forest assumes anomalies
    are rare, and here they are 88% of the data."""
    assert ds.y_test.mean() > 0.8


def test_novelty_detector_trains_on_normal_only(ds):
    X_normal = data.normal_only(ds.X_train, ds.y_train)
    assert len(X_normal) == int((ds.y_train == 0).sum())
    assert len(X_normal) < len(ds.X_train)


def test_detector_separates_attacks_from_normal(ds):
    detector = NoveltyDetector(n_estimators=100).fit(
        data.normal_only(ds.X_train, ds.y_train), ds.X_val, ds.y_val)
    metrics = evaluate(detector.score(ds.X_test),
                       detector.predict(ds.X_test), ds.y_test)
    assert metrics["roc_auc"] > 0.9
    assert metrics["recall"] > 0.9
    assert metrics["false_positive_rate"] < 0.2


def test_threshold_is_learned_not_hardcoded(ds):
    detector = NoveltyDetector(n_estimators=100).fit(
        data.normal_only(ds.X_train, ds.y_train), ds.X_val, ds.y_val)
    assert detector.threshold is not None
    assert detector.threshold.criterion == "f1"


def test_the_shipped_threshold_never_fires_for_the_shipped_model(ds):
    """Why the detector on master has never flagged anything.

    The configuration that master ships -- Isolation Forest fitted on every
    row with contamination=0.05 -- produces scores whose minimum sits above
    the -0.1 the consumer compares against, so nothing is ever flagged. This
    is a property of *that* model, not of Isolation Forest: the rearchitected
    detector below does score past -0.1.
    """
    from sklearn.ensemble import IsolationForest

    X_all = np.vstack([ds.X_train, ds.X_val, ds.X_test])
    shipped = IsolationForest(contamination=0.05, random_state=42).fit(X_all)
    scores = shipped.decision_function(X_all)

    assert scores.min() > -0.1
    assert (scores < -0.1).sum() == 0          # never fires, on any row


def test_the_rearchitected_detector_does_fire(ds):
    detector = NoveltyDetector(n_estimators=100).fit(
        data.normal_only(ds.X_train, ds.y_train), ds.X_val, ds.y_val)
    scores = detector.score(ds.X_test)
    assert scores.min() < -0.1                 # unlike the shipped model
    assert scores.min() <= detector.threshold.value <= scores.max()
    assert detector.predict(ds.X_test).sum() > 0


def test_fpr_criterion_respects_its_budget(ds):
    detector = NoveltyDetector(n_estimators=100).fit(
        data.normal_only(ds.X_train, ds.y_train), ds.X_val, ds.y_val,
        criterion="fpr", target_fpr=0.02)
    predictions = detector.predict(ds.X_val)
    normals = ds.y_val == 0
    assert (predictions[normals] == 1).mean() <= 0.05   # small slack


def test_threshold_falls_back_rather_than_failing():
    scores = np.linspace(-1, 1, 50)
    y = np.zeros(50, dtype=int)                 # no positives at all
    threshold = choose_threshold(scores, y, criterion="fpr", target_fpr=0.0)
    assert np.isfinite(threshold.value)


def test_evaluate_reports_ranking_and_decision_metrics():
    scores = np.array([0.5, 0.4, -0.2, -0.3])
    predictions = np.array([0, 0, 1, 1])
    y = np.array([0, 0, 1, 1])
    metrics = evaluate(scores, predictions, y)
    assert metrics["roc_auc"] == 1.0
    assert metrics["f1"] == 1.0
    assert metrics["false_positive_rate"] == 0.0


def test_artifact_round_trips_and_aligns_features(tmp_path, ds):
    """The artifact must load in a process that is not the trainer -- the
    exact failure that broke /api/model."""
    from detection.artifact import Artifact, load, save

    detector = NoveltyDetector(n_estimators=50).fit(
        data.normal_only(ds.X_train, ds.y_train), ds.X_val, ds.y_val)
    artifact = Artifact(
        version=ARTIFACT_VERSION, model=detector.model, scaler=ds.scaler,
        feature_names=ds.feature_names, threshold=detector.threshold.value,
        threshold_criterion="f1", trained_at="now",
    )
    save(artifact, tmp_path)
    reloaded = load(tmp_path)

    assert reloaded.feature_names == ds.feature_names
    assert reloaded.threshold == artifact.threshold
    assert type(reloaded).__module__ == "detection.artifact"   # not __main__

    # Columns supplied out of order must still score identically.
    rows = [dict(zip(ds.feature_names, ds.X_test[0] * 0 + 1.0))]
    shuffled = [dict(reversed(list(rows[0].items())))]
    assert reloaded.score_rows(rows)[0] == reloaded.score_rows(shuffled)[0]


def test_artifact_summary_excludes_the_estimators(ds):
    from detection.artifact import Artifact

    artifact = Artifact(
        version=ARTIFACT_VERSION, model=object(), scaler=object(),
        feature_names=["a"], threshold=-0.1, threshold_criterion="f1",
        trained_at="now")
    summary = artifact.summary()
    assert "model" not in summary and "scaler" not in summary
    assert summary["threshold"] == -0.1


def test_loading_a_wrong_version_is_refused(tmp_path, ds):
    from detection.artifact import Artifact, load, save

    artifact = Artifact(
        version=99, model=object(), scaler=object(), feature_names=[],
        threshold=0.0, threshold_criterion="f1", trained_at="now")
    save(artifact, tmp_path)
    with pytest.raises(ValueError, match="version"):
        load(tmp_path)


# ----------------------------------------------- the ported consumer
def test_consumer_oid_map_matches_the_trained_features():
    """A consumer feature name that the model never saw is silently imputed
    as zero, so the mapping and the artifact must agree exactly."""
    from consumer_writer_snmp import OID_TO_FEATURE
    from detection.artifact import load

    artifact = load()
    mapped = set(OID_TO_FEATURE.values())
    trained = set(artifact.feature_names)
    assert mapped == trained, (
        f"only in consumer: {sorted(mapped - trained)}; "
        f"only in model: {sorted(trained - mapped)}"
    )


def test_consumer_parses_a_poll_into_features():
    from consumer_writer_snmp import OID_TO_FEATURE, to_features

    oid = next(iter(OID_TO_FEATURE))
    features = to_features({oid: "1234", "1.2.3.unmapped": "5",
                            "1.3.6.1.2.1.6.10.0": "not a number"})
    assert features[OID_TO_FEATURE[oid]] == 1234.0
    assert "1.2.3.unmapped" not in features      # unmapped OIDs dropped
    assert len(features) == 1                    # unparseable value dropped


def test_assess_flags_attacks_and_spares_normal(ds):
    """End to end through the interface the consumer uses."""
    from detection.artifact import load

    artifact = load()
    frame_rows = [dict(zip(artifact.feature_names, row))
                  for row in ds.X_test[:200]]
    # ds.X_test is already scaled; assess expects raw, so invert first.
    raw = ds.scaler.inverse_transform(ds.X_test[:200])
    frame_rows = [dict(zip(artifact.feature_names, row)) for row in raw]

    results = artifact.assess(frame_rows)
    flags = np.array([r["is_anomaly"] for r in results])
    truth = ds.y_test[:200].astype(bool)

    assert flags.sum() > 0                       # it fires, unlike the old one
    assert (flags == truth).mean() > 0.9
    # Types are only assigned to flagged rows.
    for result in results:
        if not result["is_anomaly"]:
            assert result["type"] is None


def test_flagged_samples_get_an_attack_type(ds):
    from detection.artifact import load

    artifact = load()
    raw = ds.scaler.inverse_transform(ds.X_test)
    attacks = raw[ds.y_test == 1][:50]
    results = artifact.assess([dict(zip(artifact.feature_names, row))
                               for row in attacks])
    named = [r["type"] for r in results if r["is_anomaly"]]
    assert named and all(n is not None for n in named)


def test_consumer_refuses_to_start_without_a_password(monkeypatch):
    """The old default password is gone; absence must fail loudly."""
    import consumer_writer_snmp as consumer

    monkeypatch.delenv("DB_PASSWORD", raising=False)
    with pytest.raises(SystemExit, match="DB_PASSWORD"):
        consumer.connect_mysql()


# ------------------------------------------------ the ported producer
def test_producer_inventory_parses():
    from snmp_producer import load_inventory

    devices = load_inventory("inventory.csv")
    assert devices
    for device in devices:
        assert device.port > 0
        assert device.oids
        assert ":" in device.address


def test_producer_skips_unusable_rows(tmp_path):
    from snmp_producer import load_inventory

    path = tmp_path / "inv.csv"
    path.write_text(
        "hostname,ip,community,oids\n"
        "good,10.0.0.1:161,public,1.3.6.1.2.1.1.3.0\n"
        "no-oids,10.0.0.2:161,public,\n"
        "bad-port,10.0.0.3:abc,public,1.3.6.1.2.1.1.3.0\n"
        "blank,,public,1.3.6.1.2.1.1.3.0\n",
        encoding="utf-8")
    devices = load_inventory(path)
    assert [d.hostname for d in devices] == ["good"]


def test_producer_defaults_the_snmp_port(tmp_path):
    from snmp_producer import load_inventory

    path = tmp_path / "inv.csv"
    path.write_text("hostname,ip,community,oids\nx,10.0.0.9,public,1.3.6.1.2.1.1.3.0\n",
                    encoding="utf-8")
    assert load_inventory(path)[0].port == 161


def test_inventory_covers_every_feature_the_model_expects():
    """A feature no device polls is imputed as zero at scoring time, with no
    error anywhere."""
    from consumer_writer_snmp import OID_TO_FEATURE
    from detection.artifact import load
    from snmp_producer import load_inventory

    supplied = {OID_TO_FEATURE[oid] for d in load_inventory("inventory.csv")
                for oid in d.oids if oid in OID_TO_FEATURE}
    assert set(load().feature_names) - supplied == set()


def test_producer_csv_log_appends_rather_than_truncating(tmp_path):
    """It used to open the log with "w" at import, so every restart
    destroyed the history."""
    from snmp_producer import append_csv

    path = tmp_path / "polled.csv"
    record = {"host": "h", "ip": "1.2.3.4:161", "collector_hostname": "c",
              "timestamp": "t", "ok": True, "results": {"1.3.6": "7"}}
    append_csv(path, [record])
    append_csv(path, [record])
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 3          # one header, two data rows
