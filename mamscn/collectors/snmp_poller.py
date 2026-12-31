"""SNMP collector: poll the inventory and publish raw polls to Kafka.

Changes from the original producer:
  * messages are keyed by device_id, so one device's samples always land on one
    partition and arrive in order -- counter rates depend on that;
  * failed polls are published too, so the gap is recorded rather than lost;
  * no CSV side-channel and no inline database write: the collector's only job
    is to get the reading onto the bus;
  * sysUpTime is always polled, so the pipeline can tell a reboot from a
    counter rollover.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
from pathlib import Path

from kafka import KafkaProducer
from pysnmp.hlapi.v3arch.asyncio import (
    CommunityData,
    ContextData,
    ObjectIdentity,
    ObjectType,
    SnmpEngine,
    UdpTransportTarget,
    get_cmd,
)

from ..config import COLLECTOR, KAFKA
from ..pipeline.oid_map import SYS_UPTIME_OID
from ..pipeline.schemas import RawPoll, utcnow

log = logging.getLogger("mamscn.snmp")

DEFAULT_TIMEOUT = 3.0
DEFAULT_RETRIES = 1


class Device:
    __slots__ = ("device_id", "hostname", "host", "port", "community", "oids", "device_type")

    def __init__(self, row: dict[str, str]) -> None:
        address = row["ip"].strip()
        host, _, port = address.partition(":")
        self.hostname = row.get("hostname", host).strip()
        self.device_id = row.get("device_id", "").strip() or self.hostname
        self.host = host
        self.port = int(port or 161)
        self.community = (row.get("community") or "public").strip()
        self.device_type = (row.get("device_type") or "generic").strip()
        oids = [o.strip() for o in (row.get("oids") or "").split(";") if o.strip()]
        if SYS_UPTIME_OID not in oids:
            oids.insert(0, SYS_UPTIME_OID)
        self.oids = oids

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"


def load_inventory(path: str | Path) -> list[Device]:
    with open(path, newline="", encoding="utf-8") as handle:
        devices = [Device(row) for row in csv.DictReader(handle) if row.get("ip")]
    return [d for d in devices if d.oids]


def build_producer() -> KafkaProducer:
    return KafkaProducer(
        bootstrap_servers=KAFKA.bootstrap,
        key_serializer=lambda k: k.encode("utf-8"),
        value_serializer=lambda v: json.dumps(v).encode("utf-8"),
        acks="all",            # a lost poll is a hole in the evidence
        retries=5,
        linger_ms=50,
    )


async def poll_device(engine: SnmpEngine, device: Device) -> RawPoll:
    poll = RawPoll(
        device_id=device.device_id,
        hostname=device.hostname,
        address=device.address,
        device_type=device.device_type,
        collector=COLLECTOR.name,
        polled_at=utcnow().isoformat(),
    )
    try:
        transport = await UdpTransportTarget.create(
            (device.host, device.port), timeout=DEFAULT_TIMEOUT, retries=DEFAULT_RETRIES
        )
        error_indication, error_status, error_index, var_binds = await get_cmd(
            engine,
            CommunityData(device.community, mpModel=1),
            transport,
            ContextData(),
            *[ObjectType(ObjectIdentity(oid)) for oid in device.oids],
        )
    except Exception as exc:                      # transport / resolution failure
        poll.error = f"{type(exc).__name__}: {exc}"
        return poll

    if error_indication:
        poll.error = str(error_indication)
    elif error_status:
        failed = var_binds[int(error_index) - 1][0] if error_index else "?"
        poll.error = f"{error_status.prettyPrint()} at {failed}"
    else:
        poll.varbinds = {str(vb[0]): str(vb[1]) for vb in var_binds}
    return poll


async def poll_round(engine: SnmpEngine, devices: list[Device], producer: KafkaProducer) -> None:
    polls = await asyncio.gather(*(poll_device(engine, d) for d in devices))
    failures = 0
    for poll in polls:
        producer.send(KAFKA.topic_metrics, key=poll.device_id, value=poll.to_json())
        if poll.error:
            failures += 1
            log.warning("poll failed %s: %s", poll.device_id, poll.error)
    producer.flush()
    log.info("published %d polls (%d failed)", len(polls), failures)


async def main_async(once: bool = False) -> None:
    devices = load_inventory(COLLECTOR.inventory_path)
    if not devices:
        raise SystemExit(f"no pollable devices in {COLLECTOR.inventory_path}")
    log.info("polling %d devices every %ss", len(devices), COLLECTOR.poll_interval)

    engine = SnmpEngine()
    producer = build_producer()
    try:
        while True:
            await poll_round(engine, devices, producer)
            if once:
                return
            await asyncio.sleep(COLLECTOR.poll_interval)
    finally:
        producer.flush()
        producer.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="MAMSCN SNMP collector")
    parser.add_argument("--once", action="store_true", help="run a single poll round")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    try:
        asyncio.run(main_async(once=args.once))
    except KeyboardInterrupt:
        log.info("collector stopped")


if __name__ == "__main__":
    main()
