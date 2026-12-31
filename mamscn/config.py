"""Central configuration. Values come from the environment / .env only.

No credential is ever hardcoded here; see .env.example for the full list.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _req(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(
            f"Missing required environment variable {name!r}. "
            "Copy .env.example to .env and fill it in."
        )
    return value


@dataclass(frozen=True)
class KafkaConfig:
    bootstrap: str = os.getenv("KAFKA_BOOTSTRAP", "localhost:9092")
    topic_metrics: str = os.getenv("KAFKA_TOPIC_METRICS", "snmp_metrics")
    consumer_group: str = os.getenv("KAFKA_CONSUMER_GROUP", "mamscn-pipeline")


@dataclass(frozen=True)
class CollectorConfig:
    poll_interval: int = int(os.getenv("POLL_INTERVAL_SECONDS", "10"))
    inventory_path: str = os.getenv("INVENTORY_PATH", "inventory.csv")
    name: str = os.getenv("COLLECTOR_NAME", "collector-01")


def pg_dsn(readonly: bool = False) -> str:
    """Connection string for the writer role, or the read-only agent role."""
    host = os.getenv("PGHOST", "localhost")
    port = os.getenv("PGPORT", "5433")
    db = os.getenv("PGDATABASE", "mamscn")
    if readonly:
        user, password = _req("PG_READONLY_USER"), _req("PG_READONLY_PASSWORD")
    else:
        user, password = _req("PGUSER"), _req("PGPASSWORD")
    return f"postgresql://{user}:{password}@{host}:{port}/{db}"


KAFKA = KafkaConfig()
COLLECTOR = CollectorConfig()
