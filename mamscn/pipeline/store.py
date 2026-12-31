"""PostgreSQL writer. The only module that holds write credentials."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Sequence

import psycopg
from psycopg.rows import tuple_row

from ..config import pg_dsn
from .schemas import NormalizedEvent, NormalizedMetric


class Store:
    def __init__(self, dsn: str | None = None) -> None:
        self._conn = psycopg.connect(dsn or pg_dsn(), autocommit=False)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ----------------------------------------------------------- inventory
    def upsert_device(
        self, device_id: str, hostname: str, address: str, device_type: str
    ) -> None:
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO devices (device_id, hostname, address, device_type)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (device_id) DO UPDATE
                   SET hostname = EXCLUDED.hostname,
                       address  = EXCLUDED.address
                """,
                (device_id, hostname, address, device_type),
            )

    # -------------------------------------------------------------- writes
    def write(
        self,
        metrics: Sequence[NormalizedMetric],
        events: Sequence[NormalizedEvent] = (),
    ) -> None:
        """Write one poll's output. Caller commits only after this returns."""
        if not metrics and not events:
            return
        with self._conn.cursor() as cur:
            if metrics:
                cur.executemany(
                    """
                    INSERT INTO metrics (device_id, observed_at, metric, interface,
                                         value, unit, quality, source,
                                         raw_oid, raw_value, collector)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (device_id, observed_at, metric, interface)
                    DO NOTHING
                    """,
                    [
                        (m.device_id, m.observed_at, m.metric, m.interface,
                         m.value, m.unit, m.quality, m.source,
                         m.raw_oid, m.raw_value, m.collector)
                        for m in metrics
                    ],
                )
            if events:
                cur.executemany(
                    """
                    INSERT INTO events (device_id, observed_at, source,
                                        severity, kind, message, attributes)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    """,
                    [
                        (e.device_id, e.observed_at, e.source,
                         e.severity, e.kind, e.message,
                         psycopg.types.json.Jsonb(e.attributes))
                        for e in events
                    ],
                )

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    # --------------------------------------------------------------- reads
    def latest_counter_samples(
        self, lookback: timedelta = timedelta(hours=1)
    ) -> list[tuple[str, str, str, datetime, float]]:
        """Seed the normalizer after a restart: last valid sample per series."""
        since = datetime.now(timezone.utc) - lookback
        with self._conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (device_id, metric, interface)
                       device_id, metric, interface, observed_at, value
                  FROM metrics
                 WHERE observed_at >= %s
                   AND quality = 'valid'
                   AND value IS NOT NULL
                   -- absolute counters only; '_' is a LIKE wildcard, so
                   -- compare the suffix directly rather than pattern-matching
                   AND right(metric, 8) <> '_per_sec'
                 ORDER BY device_id, metric, interface, observed_at DESC
                """,
                (since,),
            )
            return cur.fetchall()

    def read_metrics(
        self,
        device_id: str,
        metric: str,
        start: datetime,
        end: datetime,
        interface: str | None = None,
        limit: int = 5000,
    ) -> list[tuple]:
        clause = "AND interface = %s" if interface else ""
        params: list[object] = [device_id, metric, start, end]
        if interface:
            params.append(interface)
        params.append(limit)
        with self._conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                f"""
                SELECT observed_at, interface, value, unit, quality, raw_oid
                  FROM metrics
                 WHERE device_id = %s AND metric = %s
                   AND observed_at >= %s AND observed_at < %s {clause}
                 ORDER BY observed_at
                 LIMIT %s
                """,
                params,
            )
            return cur.fetchall()

    # ------------------------------------------------------ detection reads
    def load_series(
        self, start: datetime, end: datetime, device_id: str | None = None
    ) -> list[tuple[str, str, str, datetime, float | None, str]]:
        """Every observation in a window, for the detection pass.

        Rows with quality <> 'valid' are returned too: 'unavailable' is what
        the missing-heartbeat rule detects on.
        """
        clause = "AND device_id = %s" if device_id else ""
        params: list[object] = [start, end]
        if device_id:
            params.append(device_id)
        with self._conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                f"""
                SELECT device_id, metric, interface, observed_at, value, quality
                  FROM metrics
                 WHERE observed_at >= %s AND observed_at < %s {clause}
                 ORDER BY device_id, metric, interface, observed_at
                """,
                params,
            )
            return cur.fetchall()

    def load_links(self) -> dict[str, set[str]]:
        """Adjacency map for topology-aware correlation."""
        links: dict[str, set[str]] = {}
        with self._conn.cursor(row_factory=tuple_row) as cur:
            cur.execute("SELECT device_id, neighbor_id FROM device_links")
            for device_id, neighbor_id in cur.fetchall():
                links.setdefault(device_id, set()).add(neighbor_id)
                links.setdefault(neighbor_id, set()).add(device_id)
        return links

    def load_link_speeds(self, start: datetime) -> dict[tuple[str, str], float]:
        """Most recent interface.speed per (device, interface)."""
        with self._conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (device_id, interface)
                       device_id, interface, value
                  FROM metrics
                 WHERE metric = 'interface.speed'
                   AND quality = 'valid' AND value IS NOT NULL
                   AND observed_at >= %s
                 ORDER BY device_id, interface, observed_at DESC
                """,
                (start,),
            )
            return {(d, i): float(v) for d, i, v in cur.fetchall()}

    # ----------------------------------------------------- detection writes
    def record_incident(self, draft) -> tuple[str, bool]:
        """Open an incident, or update the open one with this fingerprint.

        Returns (incident_id, created). The partial unique index on
        fingerprint WHERE status='open' is what makes the dedup atomic rather
        than a read-then-write race between detection runs.
        """
        with self._conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                """
                INSERT INTO incidents (device_id, title, severity, fingerprint,
                                       opened_at, last_seen_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (fingerprint) WHERE status = 'open'
                DO UPDATE SET last_seen_at = GREATEST(incidents.last_seen_at,
                                                      EXCLUDED.last_seen_at),
                              severity     = EXCLUDED.severity,
                              title        = EXCLUDED.title
                RETURNING incident_id, (xmax::text::bigint = 0) AS created
                """,
                (draft.device_id, draft.title, draft.severity, draft.fingerprint,
                 draft.started_at, draft.last_seen_at),
            )
            incident_id, created = cur.fetchone()
            return str(incident_id), bool(created)

    def record_symptoms(self, incident_id: str, symptoms) -> int:
        """Attach symptoms to an incident, skipping ones already recorded."""
        written = 0
        with self._conn.cursor(row_factory=tuple_row) as cur:
            for s in symptoms:
                cur.execute(
                    """
                    SELECT symptom_id FROM symptoms
                     WHERE incident_id = %s AND detector = %s
                       AND device_id = %s AND interface = %s
                       AND coalesce(metric, '') = coalesce(%s, '')
                       AND started_at = %s
                    """,
                    (incident_id, s.detector, s.device_id, s.interface,
                     s.metric, s.started_at),
                )
                existing = cur.fetchone()
                if existing:
                    cur.execute(
                        "UPDATE symptoms SET last_seen_at = GREATEST(last_seen_at, %s) "
                        "WHERE symptom_id = %s",
                        (s.last_seen_at, existing[0]),
                    )
                    continue
                cur.execute(
                    """
                    INSERT INTO symptoms (incident_id, device_id, detector, metric,
                                          interface, severity, summary,
                                          started_at, last_seen_at, details)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (incident_id, s.device_id, s.detector, s.metric, s.interface,
                     s.severity, s.summary, s.started_at, s.last_seen_at,
                     psycopg.types.json.Jsonb(s.details)),
                )
                written += 1
        return written

    def resolve_stale_incidents(self, older_than: datetime) -> int:
        """Close open incidents whose symptoms stopped recurring."""
        with self._conn.cursor() as cur:
            cur.execute(
                """
                UPDATE incidents
                   SET status = 'resolved', closed_at = now()
                 WHERE status = 'open' AND last_seen_at < %s
                """,
                (older_than,),
            )
            return cur.rowcount

    def cursor(self) -> psycopg.Cursor:
        return self._conn.cursor()
