"""Kafka -> score -> MySQL.

Ported to the trained artifact. What changed and why:

* The threshold is no longer a constant in this file. It comes from the
  artifact, alongside the model that produced the scores it judges. The old
  `ANOMALY_THRESHOLD = -0.1` was below the lowest score the shipped model
  could produce, so this consumer labelled every sample "Normal" and nobody
  noticed -- all 442 rows of the recorded output say so.
* Feature alignment is the artifact's job. This file used to build a feature
  vector itself and reindex it against a separately-pickled column list; if
  those ever disagreed the scores were silently wrong.
* The attack-type classifier is consulted only for samples the detector
  flagged, which is how it was trained.
* No credential is hardcoded. The old default password is gone.
"""
import csv
import json
import os
from datetime import datetime

from dotenv import load_dotenv

from detection.artifact import load as load_artifact

load_dotenv()

KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "localhost:9092")
KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "snmp_metrics")
OUTPUT_CSV = os.getenv("OUTPUT_CSV", "snmp_consumed_ai.csv")

# OID -> the feature names the model was trained with.
OID_TO_FEATURE = {
    "1.3.6.1.2.1.2.2.1.10.11": "ifInOctets11",
    "1.3.6.1.2.1.2.2.1.16.11": "ifOutOctets11",
    "1.3.6.1.2.1.2.2.1.19.11": "ifoutDiscards11",
    "1.3.6.1.2.1.2.2.1.11.11": "ifInUcastPkts11",
    "1.3.6.1.2.1.2.2.1.12.11": "ifInNUcastPkts11",
    "1.3.6.1.2.1.2.2.1.13.11": "ifInDiscards11",
    "1.3.6.1.2.1.2.2.1.17.11": "ifOutUcastPkts11",
    "1.3.6.1.2.1.2.2.1.18.11": "ifOutNUcastPkts11",
    "1.3.6.1.2.1.6.15.0": "tcpOutRsts",
    "1.3.6.1.2.1.6.10.0": "tcpInSegs",
    "1.3.6.1.2.1.6.11.0": "tcpOutSegs",
    "1.3.6.1.2.1.6.6.0": "tcpPassiveOpens",
    "1.3.6.1.2.1.6.12.0": "tcpRetransSegs",
    "1.3.6.1.2.1.6.9.0": "tcpCurrEstab",
    "1.3.6.1.2.1.6.8.0": "tcpEstabResets",
    # The dataset header is literally "tcp?ActiveOpens"; kept so the feature
    # name matches what the model was trained on.
    "1.3.6.1.2.1.6.5.0": "tcp?ActiveOpens",
    "1.3.6.1.2.1.7.1.0": "udpInDatagrams",
    "1.3.6.1.2.1.7.4.0": "udpOutDatagrams",
    "1.3.6.1.2.1.7.3.0": "udpInErrors",
    "1.3.6.1.2.1.7.2.0": "udpNoPorts",
    "1.3.6.1.2.1.4.3.0": "ipInReceives",
    "1.3.6.1.2.1.4.9.0": "ipInDelivers",
    "1.3.6.1.2.1.4.10.0": "ipOutRequests",
    "1.3.6.1.2.1.4.11.0": "ipOutDiscards",
    "1.3.6.1.2.1.4.8.0": "ipInDiscards",
    "1.3.6.1.2.1.4.6.0": "ipForwDatagrams",
    "1.3.6.1.2.1.4.12.0": "ipOutNoRoutes",
    "1.3.6.1.2.1.4.5.0": "ipInAddrErrors",
    "1.3.6.1.2.1.5.1.0": "icmpInMsgs",
    "1.3.6.1.2.1.5.3.0": "icmpInDestUnreachs",
    "1.3.6.1.2.1.5.14.0": "icmpOutMsgs",
    "1.3.6.1.2.1.5.23.0": "icmpOutDestUnreachs",
    "1.3.6.1.2.1.5.8.0": "icmpInEchos",
    "1.3.6.1.2.1.5.21.0": "icmpOutEchoReps",
}

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS snmp_metrics_ai (
    id INT AUTO_INCREMENT PRIMARY KEY,
    host VARCHAR(255),
    ip VARCHAR(50),
    collector_hostname VARCHAR(255),
    timestamp VARCHAR(30),
    results JSON,
    anomaly_score FLOAT,
    anomaly_flag VARCHAR(20),
    anomaly_type VARCHAR(50),
    anomaly_timestamp VARCHAR(30),
    INDEX idx_timestamp (timestamp),
    INDEX idx_flag (anomaly_flag)
)
"""

INSERT_ROW = """
INSERT INTO snmp_metrics_ai (
    host, ip, collector_hostname, timestamp, results,
    anomaly_score, anomaly_flag, anomaly_type, anomaly_timestamp
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def connect_mysql():
    # Configuration is checked before the driver is imported, so a missing
    # password reports itself as a missing password rather than as whichever
    # dependency happens to be absent too.
    password = os.getenv("DB_PASSWORD")
    if password is None:
        raise SystemExit(
            "DB_PASSWORD is not set. Put it in .env or the environment; it is "
            "no longer defaulted in the source."
        )

    # Imported here, not at module scope: the OID mapping and feature parsing
    # below are useful (and testable) without a database driver installed.
    import mysql.connector

    return mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3307")),
        user=os.getenv("DB_USER", "snmpuser"),
        password=password,
        database=os.getenv("DB_NAME", "snmp_db"),
    )


def to_features(results: dict) -> dict[str, float]:
    """Map a poll's OIDs to model features, skipping what will not parse."""
    features: dict[str, float] = {}
    for oid, raw in results.items():
        name = OID_TO_FEATURE.get(oid)
        if name is None:
            continue
        try:
            features[name] = float(raw)
        except (TypeError, ValueError):
            continue
    return features


def main() -> None:
    from kafka import KafkaConsumer

    artifact = load_artifact()
    print(f"loaded detector trained {artifact.trained_at}")
    print(f"  threshold {artifact.threshold:.6f} "
          f"({artifact.threshold_criterion}), "
          f"{len(artifact.feature_names)} features")
    print(f"  held-out F1 {artifact.metrics.get('f1')}, "
          f"FPR {artifact.metrics.get('false_positive_rate')}")

    db = connect_mysql()
    cursor = db.cursor()
    cursor.execute(CREATE_TABLE)
    db.commit()

    write_header = not os.path.exists(OUTPUT_CSV)
    csv_file = open(OUTPUT_CSV, "a", newline="", encoding="utf-8")
    csv_writer = csv.writer(csv_file)
    if write_header:
        csv_writer.writerow([
            "host", "ip", "collector_hostname", "timestamp", "feature",
            "value", "anomaly_score", "anomaly_flag", "anomaly_type",
            "anomaly_timestamp",
        ])

    consumer = KafkaConsumer(
        KAFKA_TOPIC,
        bootstrap_servers=KAFKA_BOOTSTRAP,
        auto_offset_reset="latest",
        enable_auto_commit=True,
        value_deserializer=lambda m: json.loads(m.decode("utf-8")),
    )
    print(f"consuming {KAFKA_TOPIC} from {KAFKA_BOOTSTRAP}")

    try:
        for message in consumer:
            record = message.value
            results = record.get("results", {})

            # A failed poll is recorded, not skipped. Dropping it made an
            # unreachable device indistinguishable from a quiet one: the
            # gap simply did not appear anywhere. The score is NULL because
            # nothing was measured -- never 0, which would read as "no
            # traffic".
            if record.get("ok") is False or "error" in results:
                reason = results.get("error", "unknown")
                cursor.execute(INSERT_ROW, (
                    record.get("host"), record.get("ip"),
                    record.get("collector_hostname"), record.get("timestamp"),
                    json.dumps({"error": reason}), None, "Unavailable",
                    None, datetime.now().isoformat(),
                ))
                db.commit()
                print(f"unavailable {record.get('ip')}: {reason}")
                continue

            features = to_features(results)
            if not features:
                print(f"skipping {record.get('ip')}: no usable features")
                continue

            try:
                # One call: align, scale, score, decide, and label.
                assessment = artifact.assess([features])[0]
            except Exception as exc:
                print(f"scoring failed for {record.get('ip')}: {exc}")
                continue

            flagged_at = (datetime.now().isoformat()
                          if assessment["is_anomaly"] else None)

            cursor.execute(INSERT_ROW, (
                record.get("host"), record.get("ip"),
                record.get("collector_hostname"), record.get("timestamp"),
                json.dumps(features), assessment["score"],
                assessment["flag"], assessment["type"], flagged_at,
            ))
            db.commit()

            for name, value in features.items():
                csv_writer.writerow([
                    record.get("host"), record.get("ip"),
                    record.get("collector_hostname"), record.get("timestamp"),
                    name, value, assessment["score"], assessment["flag"],
                    assessment["type"], flagged_at,
                ])
            csv_file.flush()

            if assessment["is_anomaly"]:
                print(f"ANOMALY {record.get('ip')} "
                      f"({assessment['type'] or 'unclassified'}) "
                      f"score={assessment['score']:.4f}")
            else:
                print(f"normal  {record.get('ip')} "
                      f"score={assessment['score']:.4f}")
    except KeyboardInterrupt:
        print("stopping")
    finally:
        csv_file.close()
        cursor.close()
        db.close()
        consumer.close()


if __name__ == "__main__":
    main()
