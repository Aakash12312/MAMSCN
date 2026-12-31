"""Kafka -> normalize -> store.

Deliberately does no inference. The old consumer scored every message with
Isolation Forest inline with the database write, which meant model latency sat
on the ingest path and a model error lost the record. Detection now runs as a
separate pass over stored data (mamscn/detection/runner.py).

Offsets are committed only after the write commits, so a crash replays the
message and the metrics primary key makes the replay a no-op.
"""
from __future__ import annotations

import json
import logging
import signal
from types import FrameType

from kafka import KafkaConsumer

from ..config import KAFKA
from .normalize import Normalizer
from .schemas import RawPoll
from .store import Store

log = logging.getLogger("mamscn.consumer")

_running = True


def _stop(signum: int, frame: FrameType | None) -> None:
    global _running
    _running = False
    log.info("shutdown requested (signal %s)", signum)


def build_consumer() -> KafkaConsumer:
    return KafkaConsumer(
        KAFKA.topic_metrics,
        bootstrap_servers=KAFKA.bootstrap,
        group_id=KAFKA.consumer_group,
        auto_offset_reset="earliest",
        enable_auto_commit=False,          # we commit after the DB commit
        max_poll_records=200,
        value_deserializer=lambda m: json.loads(m.decode("utf-8")),
        key_deserializer=lambda k: k.decode("utf-8") if k else None,
    )


def seed_normalizer(store: Store, normalizer: Normalizer) -> int:
    """Reload the last counter reading per series so restarts stay accurate."""
    rows = store.latest_counter_samples()
    for device_id, metric, interface, observed_at, value in rows:
        normalizer.seed((device_id, metric, interface), observed_at, float(value))
    return len(rows)


def run() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    normalizer = Normalizer()
    consumer = build_consumer()

    with Store() as store:
        seeded = seed_normalizer(store, normalizer)
        log.info("seeded %d counter series from the database", seeded)
        log.info("consuming %s from %s", KAFKA.topic_metrics, KAFKA.bootstrap)

        while _running:
            batch = consumer.poll(timeout_ms=1000)
            if not batch:
                continue

            handled = 0
            try:
                for records in batch.values():
                    for record in records:
                        poll = RawPoll.from_json(record.value)
                        metrics, events = normalizer.normalize(poll)
                        store.write(metrics, events)
                        handled += 1
                store.commit()
            except Exception:
                store.rollback()
                log.exception("batch failed; offsets not committed, will replay")
                continue

            consumer.commit()
            log.info("stored %d polls", handled)

    consumer.close()
    log.info("consumer stopped")


if __name__ == "__main__":
    run()
