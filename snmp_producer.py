"""SNMP collector: poll the inventory and publish each poll to Kafka.

Ported alongside the detector and the consumer. What changed and why:

* **Poll failures are published.** They were sent, but with the error buried
  in `results`, and the consumer dropped them -- so an unreachable device
  produced silence, indistinguishable from a device with nothing to report.
  Each message now carries an explicit `ok` flag and the consumer records
  the gap.
* **Messages are keyed by device**, so one device's polls land on one
  partition and stay in order. Unkeyed, they round-robin across partitions
  and arrive interleaved.
* **`acks="all"` with retries.** The default acknowledges a write the leader
  has not yet replicated, which silently loses samples when a broker dies.
* **The CSV log is appended, not truncated.** It was opened `"w"` at import,
  so every restart destroyed the history -- and it is now optional.
* **The collector identifies itself** by hostname instead of the constant
  "local-producer". The whole point of the multi-agent design is knowing
  which collector produced a reading.
* **Timestamps are UTC and timezone-aware.** `datetime.now()` is local and
  naive, which is ambiguous across a DST boundary and across collectors in
  different zones.
* **One slow device cannot stall or crash a round**: per-device SNMP timeout
  and retries, and every exception is caught per device rather than taking
  down the whole gather.
* **The schedule does not drift.** Sleeping a fixed interval *after* each
  round made the real period `interval + round duration`.

On startup it checks the inventory's OIDs against the features the trained
model expects, and warns about any the model wants but no device supplies --
those arrive at the consumer as zero, silently.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import os
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()

log = logging.getLogger("mamscn.producer")

KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "localhost:9092")
KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "snmp_metrics")
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL_SECONDS", "10"))
INVENTORY = os.getenv("INVENTORY_PATH", "inventory.csv")
CSV_LOG = os.getenv("PRODUCER_CSV_LOG", "")          # empty disables it
COLLECTOR = os.getenv("COLLECTOR_NAME", socket.gethostname())

SNMP_TIMEOUT = float(os.getenv("SNMP_TIMEOUT_SECONDS", "3"))
SNMP_RETRIES = int(os.getenv("SNMP_RETRIES", "1"))


@dataclass
class Device:
    hostname: str
    host: str
    port: int
    community: str
    oids: list[str] = field(default_factory=list)

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"


def load_inventory(path: str | Path = INVENTORY) -> list[Device]:
    """Parse inventory.csv, skipping rows that cannot be polled."""
    path = Path(path)
    if not path.exists():
        raise SystemExit(f"inventory not found: {path}")

    devices: list[Device] = []
    with open(path, newline="", encoding="utf-8") as handle:
        for line, row in enumerate(csv.DictReader(handle), start=2):
            address = (row.get("ip") or "").strip()
            if not address:
                continue
            host, _, port = address.partition(":")
            try:
                port_number = int(port) if port else 161
            except ValueError:
                log.warning("row %d: bad port in %r, skipping", line, address)
                continue
            oids = [o.strip() for o in (row.get("oids") or "").split(";") if o.strip()]
            if not oids:
                log.warning("row %d: no OIDs for %s, skipping", line, address)
                continue
            devices.append(Device(
                hostname=(row.get("hostname") or host).strip(),
                host=host, port=port_number,
                community=(row.get("community") or "public").strip(),
                oids=oids,
            ))
    return devices


def check_model_coverage(devices: list[Device]) -> None:
    """Warn about features the model expects that nothing will supply.

    A missing feature is imputed as zero at scoring time with no error
    anywhere, which quietly shifts every score. Better to say so at startup.
    """
    try:
        from consumer_writer_snmp import OID_TO_FEATURE
        from detection.artifact import load
        expected = set(load().feature_names)
    except Exception as exc:                       # no model yet, or no deps
        log.info("skipping model coverage check (%s)", exc)
        return

    supplied = {
        OID_TO_FEATURE[oid]
        for device in devices for oid in device.oids if oid in OID_TO_FEATURE
    }
    missing = sorted(expected - supplied)
    if missing:
        log.warning(
            "%d feature(s) the model expects are polled by no device and will "
            "be scored as zero: %s", len(missing),
            ", ".join(missing[:8]) + ("..." if len(missing) > 8 else ""))
    else:
        log.info("inventory covers all %d model features", len(expected))


def build_producer():
    from kafka import KafkaProducer

    return KafkaProducer(
        bootstrap_servers=KAFKA_BOOTSTRAP,
        key_serializer=lambda k: k.encode("utf-8"),
        value_serializer=lambda v: json.dumps(v).encode("utf-8"),
        # A lost sample is a hole in the record, so wait for replication.
        acks="all",
        retries=5,
        linger_ms=50,
    )


async def poll_device(engine, device: Device) -> dict[str, Any]:
    """Poll one device. Always returns a record, never raises."""
    from pysnmp.hlapi.v3arch.asyncio import (
        CommunityData, ContextData, ObjectIdentity, ObjectType,
        UdpTransportTarget, get_cmd,
    )

    record: dict[str, Any] = {
        "host": device.hostname,
        "ip": device.address,
        "collector_hostname": COLLECTOR,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ok": True,
        "results": {},
    }
    try:
        transport = await UdpTransportTarget.create(
            (device.host, device.port), timeout=SNMP_TIMEOUT, retries=SNMP_RETRIES)
        indication, status, index, var_binds = await get_cmd(
            engine,
            CommunityData(device.community, mpModel=1),
            transport,
            ContextData(),
            *[ObjectType(ObjectIdentity(oid)) for oid in device.oids],
        )
    except Exception as exc:
        # One unreachable device must not take down the round.
        record["ok"] = False
        record["results"] = {"error": f"{type(exc).__name__}: {exc}"}
        return record

    if indication:
        record["ok"] = False
        record["results"] = {"error": str(indication)}
    elif status:
        failed = var_binds[int(index) - 1][0] if index else "?"
        record["ok"] = False
        record["results"] = {"error": f"{status.prettyPrint()} at {failed}"}
    else:
        record["results"] = {str(vb[0]): str(vb[1]) for vb in var_binds}
    return record


def append_csv(path: Path, records: list[dict[str, Any]]) -> None:
    """Append one row per OID. Never truncates: the log is history."""
    header = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if header:
            writer.writerow(["hostname", "ip", "collector_hostname",
                             "timestamp", "ok", "oid", "value"])
        for record in records:
            for oid, value in record["results"].items():
                writer.writerow([record["host"], record["ip"],
                                 record["collector_hostname"],
                                 record["timestamp"], record["ok"], oid, value])


async def poll_round(engine, devices: list[Device], producer,
                     csv_path: Path | None) -> tuple[int, int]:
    records = await asyncio.gather(*(poll_device(engine, d) for d in devices))
    failures = 0
    for record in records:
        # Keyed by device: one device's samples stay on one partition, in order.
        producer.send(KAFKA_TOPIC, key=record["host"], value=record)
        if not record["ok"]:
            failures += 1
            log.warning("poll failed %s: %s", record["ip"],
                        record["results"].get("error"))
    producer.flush()
    if csv_path is not None:
        await asyncio.to_thread(append_csv, csv_path, records)
    return len(records), failures


async def main_async(once: bool = False) -> None:
    devices = load_inventory()
    if not devices:
        raise SystemExit(f"no pollable devices in {INVENTORY}")
    check_model_coverage(devices)

    from pysnmp.hlapi.v3arch.asyncio import SnmpEngine

    engine = SnmpEngine()
    producer = build_producer()
    csv_path = Path(CSV_LOG) if CSV_LOG else None

    log.info("polling %d device(s) every %ss as %s -> %s/%s",
             len(devices), POLL_INTERVAL, COLLECTOR, KAFKA_BOOTSTRAP, KAFKA_TOPIC)

    loop = asyncio.get_running_loop()
    try:
        # Fixed cadence: sleeping a constant interval after each round makes
        # the true period interval + round duration, which drifts.
        next_run = loop.time()
        while True:
            total, failures = await poll_round(engine, devices, producer, csv_path)
            log.info("published %d poll(s), %d failed", total, failures)
            if once:
                return
            next_run += POLL_INTERVAL
            delay = next_run - loop.time()
            if delay < 0:
                log.warning("a round took longer than the %ss interval", POLL_INTERVAL)
                next_run = loop.time()
                delay = 0
            await asyncio.sleep(delay)
    finally:
        producer.flush()
        producer.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="MAMSCN SNMP collector")
    parser.add_argument("--once", action="store_true", help="a single poll round")
    parser.add_argument("--check", action="store_true",
                        help="parse the inventory and check model coverage, "
                             "then exit without polling")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    if args.check:
        devices = load_inventory()
        for device in devices:
            log.info("%s at %s, %d OIDs", device.hostname, device.address,
                     len(device.oids))
        check_model_coverage(devices)
        return

    try:
        asyncio.run(main_async(once=args.once))
    except KeyboardInterrupt:
        log.info("collector stopped")


if __name__ == "__main__":
    main()
