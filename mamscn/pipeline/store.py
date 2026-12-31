"""PostgreSQL writer. The only module that holds write credentials."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable, Sequence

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

    def cursor(self) -> psycopg.Cursor:
        return self._conn.cursor()
