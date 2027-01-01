"""Where the dashboard reads its data from.

Two sources behind one interface. MySQL is the real one, written by the
Kafka consumer. The CSV source reads the recorded polling data already in the
repository, so the dashboard can be developed, demonstrated and reviewed
without standing up Kafka, MySQL and the SNMP simulators first.

Which one is in use is reported by /api/health and shown in the UI. A
dashboard that quietly falls back to sample data would be worse than one that
fails.
"""
from __future__ import annotations

import os
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

TABLE = "snmp_metrics_ai"


class DataSource(ABC):
    name: str

    @abstractmethod
    def health(self) -> dict[str, Any]: ...

    @abstractmethod
    def recent(self, minutes: int, limit: int) -> pd.DataFrame: ...

    def summary(self, minutes: int = 60) -> dict[str, Any]:
        frame = self.recent(minutes, limit=50_000)
        if frame.empty:
            return {"samples": 0, "unavailable": 0, "anomalies": 0,
                    "anomaly_rate": 0.0, "devices": 0, "last_seen": None,
                    "window_minutes": minutes}
        anomalies = int((frame["anomaly_flag"] == "Anomaly").sum())
        # Polls that failed: counted apart from samples, because nothing was
        # measured and the rate should not be diluted by them.
        unavailable = int((frame["anomaly_flag"] == "Unavailable").sum())
        scored = max(len(frame) - unavailable, 1)
        return {
            "samples": int(len(frame)) - unavailable,
            "unavailable": unavailable,
            "anomalies": anomalies,
            "anomaly_rate": round(anomalies / scored, 4),
            "devices": int(frame["host"].nunique()),
            "last_seen": _iso(frame["timestamp"].max()),
            "window_minutes": minutes,
        }

    def series(self, minutes: int = 60, bucket_seconds: int = 60) -> list[dict]:
        """Samples and anomalies per time bucket."""
        frame = self.recent(minutes, limit=50_000)
        if frame.empty:
            return []
        frame = frame.copy()
        frame["ts"] = pd.to_datetime(frame["timestamp"], errors="coerce", utc=True)
        frame = frame.dropna(subset=["ts"])
        if frame.empty:
            return []
        grouped = frame.set_index("ts").resample(f"{bucket_seconds}s").agg(
            samples=("anomaly_flag", "size"),
            anomalies=("anomaly_flag", lambda s: int((s == "Anomaly").sum())),
            mean_score=("anomaly_score", "mean"),
        ).reset_index()
        return [
            {"bucket": _iso(row.ts), "samples": int(row.samples),
             "anomalies": int(row.anomalies),
             "mean_score": None if pd.isna(row.mean_score)
                           else round(float(row.mean_score), 5)}
            for row in grouped.itertuples()
        ]

    def anomalies(self, minutes: int = 1440, limit: int = 100) -> list[dict]:
        frame = self.recent(minutes, limit=50_000)
        if frame.empty:
            return []
        hits = frame[frame["anomaly_flag"] == "Anomaly"]
        hits = hits.sort_values("timestamp", ascending=False).head(limit)
        return [_row(r) for r in hits.to_dict("records")]

    def anomaly_types(self, minutes: int = 1440) -> list[dict]:
        """How many of each attack type, for the window."""
        frame = self.recent(minutes, limit=50_000)
        if frame.empty:
            return []
        hits = frame[frame["anomaly_flag"] == "Anomaly"]
        if hits.empty:
            return []
        counts = (hits["anomaly_type"].fillna("unclassified")
                  .value_counts().sort_values(ascending=False))
        total = int(counts.sum())
        return [{"type": str(name), "count": int(value),
                 "share": round(int(value) / total, 4)}
                for name, value in counts.items()]

    def score_histogram(self, minutes: int = 1440, bins: int = 24) -> dict:
        """Score distribution, split at the decision boundary.

        The shape is the useful part: a detector whose normal and anomalous
        populations overlap at the threshold is making close calls, and that
        is invisible in a count of alerts.
        """
        frame = self.recent(minutes, limit=50_000)
        if frame.empty or frame["anomaly_score"].isna().all():
            return {"bins": [], "threshold": None}
        scores = pd.to_numeric(frame["anomaly_score"], errors="coerce").dropna()
        if scores.empty:
            return {"bins": [], "threshold": None}

        counts, edges = np.histogram(scores, bins=bins)
        flags = frame.loc[scores.index, "anomaly_flag"]
        anomalous = pd.to_numeric(
            frame.loc[flags == "Anomaly", "anomaly_score"], errors="coerce"
        ).dropna()
        anomaly_counts, _ = np.histogram(anomalous, bins=edges)

        return {
            "bins": [
                {"start": round(float(edges[i]), 5),
                 "end": round(float(edges[i + 1]), 5),
                 "centre": round(float((edges[i] + edges[i + 1]) / 2), 5),
                 "anomalies": int(anomaly_counts[i]),
                 "normal": int(counts[i] - anomaly_counts[i])}
                for i in range(len(counts))
            ],
            "threshold": None,     # filled in by the API from the artifact
        }

    def devices(self, minutes: int = 1440) -> list[dict]:
        frame = self.recent(minutes, limit=50_000)
        if frame.empty:
            return []
        out = []
        for host, group in frame.groupby("host"):
            anomalies = int((group["anomaly_flag"] == "Anomaly").sum())
            out.append({
                "host": str(host),
                "ip": str(group["ip"].iloc[0]) if "ip" in group else "",
                "samples": int(len(group)),
                "anomalies": anomalies,
                "anomaly_rate": round(anomalies / len(group), 4),
                "last_seen": _iso(group["timestamp"].max()),
            })
        return sorted(out, key=lambda d: d["anomalies"], reverse=True)


def _iso(value: Any) -> str | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    return str(value)


def _row(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "host": str(record.get("host", "")),
        "ip": str(record.get("ip", "")),
        "timestamp": _iso(record.get("timestamp")),
        "score": None if record.get("anomaly_score") is None
                 else round(float(record["anomaly_score"]), 5),
        "flag": record.get("anomaly_flag"),
        "type": record.get("anomaly_type"),
    }


# ------------------------------------------------------------------ mysql
class MySQLSource(DataSource):
    name = "mysql"

    def __init__(self) -> None:
        self._config = {
            "host": os.getenv("DB_HOST", "localhost"),
            "port": int(os.getenv("DB_PORT", "3307")),
            "user": os.getenv("DB_USER", "snmpuser"),
            "password": os.getenv("DB_PASSWORD", ""),
            "database": os.getenv("DB_NAME", "snmp_db"),
        }

    def _connect(self):
        import mysql.connector
        return mysql.connector.connect(**self._config)

    def health(self) -> dict[str, Any]:
        try:
            conn = self._connect()
            cursor = conn.cursor()
            cursor.execute(f"SELECT COUNT(*) FROM {TABLE}")
            rows = cursor.fetchone()[0]
            conn.close()
            return {"source": self.name, "ok": True, "rows": int(rows),
                    "database": self._config["database"]}
        except Exception as exc:
            return {"source": self.name, "ok": False, "error": str(exc)}

    def recent(self, minutes: int, limit: int) -> pd.DataFrame:
        since = (datetime.utcnow() - timedelta(minutes=minutes)).isoformat()
        conn = self._connect()
        try:
            return pd.read_sql(
                f"SELECT host, ip, timestamp, anomaly_score, anomaly_flag, "
                f"anomaly_type FROM {TABLE} WHERE timestamp >= %s "
                f"ORDER BY timestamp DESC LIMIT %s",
                conn, params=(since, limit),
            )
        finally:
            conn.close()


# -------------------------------------------------------------------- csv
class CsvSource(DataSource):
    """Recorded data from the repository, for development and review."""
    name = "csv"

    def __init__(self, path: str | Path = "snmp_consumed_ai.csv") -> None:
        self.path = Path(path)
        self._cache: pd.DataFrame | None = None

    def _load(self) -> pd.DataFrame:
        if self._cache is not None:
            return self._cache
        if not self.path.exists():
            self._cache = pd.DataFrame()
            return self._cache
        frame = pd.read_csv(self.path)
        for column in ("host", "ip", "timestamp", "anomaly_score",
                       "anomaly_flag", "anomaly_type"):
            if column not in frame.columns:
                frame[column] = None
        # One row per poll rather than per feature: the CSV repeats every
        # metric of a poll on its own line, which would inflate every count.
        frame = frame.drop_duplicates(subset=["host", "timestamp"])
        self._cache = frame
        return frame

    def health(self) -> dict[str, Any]:
        frame = self._load()
        return {"source": self.name, "ok": not frame.empty,
                "rows": int(len(frame)), "path": str(self.path),
                "note": "recorded sample data, not a live pipeline"}

    def recent(self, minutes: int, limit: int) -> pd.DataFrame:
        frame = self._load()
        if frame.empty:
            return frame
        # The recording is historical, so a wall-clock window would return
        # nothing. Serve the most recent rows it contains instead, and say so
        # in /api/health rather than pretending they are live.
        return frame.sort_values("timestamp", ascending=False).head(limit)


def get_source() -> DataSource:
    """MySQL when configured and reachable, otherwise the recorded CSV."""
    preference = os.getenv("DATA_SOURCE", "auto").lower()
    if preference == "csv":
        return CsvSource()
    mysql_source = MySQLSource()
    if preference == "mysql":
        return mysql_source
    return mysql_source if mysql_source.health().get("ok") else CsvSource()
