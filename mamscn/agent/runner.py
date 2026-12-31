"""CLI: investigate an incident.

    python -m mamscn.agent.runner --incident <uuid>
    python -m mamscn.agent.runner --latest
    python -m mamscn.agent.runner --latest --dry-run

The agent reads through the read-only tools; this runner is the only part
that writes, and it writes only the investigation record. Nothing here can
change the network, and no remediation is ever performed: the report
recommends checks for a human.
"""
from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row


from ..detection.model import IncidentDraft, Symptom
from ..knowledge.embed import get_embedder
from ..pipeline.store import Store
from .budget import Budget
from .investigator import Investigation, Investigator, should_investigate
from .llm import LLMError, get_client

log = logging.getLogger("mamscn.agent.runner")


def load_incident(conn: psycopg.Connection, incident_id: str) -> tuple[IncidentDraft, bool]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT incident_id, device_id, title, severity, fingerprint, "
            "       investigated FROM incidents WHERE incident_id = %s",
            (incident_id,),
        )
        incident = cur.fetchone()
        if incident is None:
            raise SystemExit(f"no incident {incident_id}")
        cur.execute(
            "SELECT device_id, detector, metric, interface, severity, summary, "
            "       started_at, last_seen_at, details FROM symptoms "
            " WHERE incident_id = %s ORDER BY started_at",
            (incident_id,),
        )
        rows = cur.fetchall()

    symptoms = [
        Symptom(
            device_id=r["device_id"], detector=r["detector"], summary=r["summary"],
            started_at=r["started_at"], last_seen_at=r["last_seen_at"],
            severity=r["severity"], metric=r["metric"], interface=r["interface"],
            details=r["details"] or {},
        )
        for r in rows
    ]
    draft = IncidentDraft(
        device_id=incident["device_id"], title=incident["title"],
        severity=incident["severity"], fingerprint=incident["fingerprint"],
        symptoms=symptoms,
    )
    return draft, bool(incident["investigated"])


def latest_open_incident(conn: psycopg.Connection) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT incident_id FROM incidents WHERE status = 'open' "
            "ORDER BY last_seen_at DESC LIMIT 1"
        )
        row = cur.fetchone()
    return str(row[0]) if row else None


def persist(store: Store, incident_id: str, result: Investigation) -> str:
    """Write the investigation, its steps, and its evidence links."""
    report = result.report
    with store.cursor() as cur:
        cur.execute(
            """
            INSERT INTO investigations (
                incident_id, model, outcome, stopped_because, likely_cause,
                confidence, reasoning, report, hallucinated_refs, tool_calls,
                tool_errors, input_tokens, output_tokens, duration_seconds,
                finished_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())
            RETURNING investigation_id
            """,
            (incident_id, result.model, report.outcome, result.stopped_because,
             report.likely_cause, report.confidence, report.reasoning,
             psycopg.types.json.Jsonb(report.as_dict()),
             report.hallucinated_refs,
             result.spend["tool_calls"], result.spend["tool_errors"],
             result.spend["input_tokens"], result.spend["output_tokens"],
             result.spend["elapsed_seconds"]),
        )
        investigation_id = str(cur.fetchone()[0])

        for step in result.steps:
            cur.execute(
                "INSERT INTO investigation_steps (investigation_id, ordinal, "
                "phase, action, detail) VALUES (%s,%s,%s,%s,%s)",
                (investigation_id, step.ordinal, step.phase, step.action,
                 psycopg.types.json.Jsonb(step.detail)),
            )

        for ref in report.citations:
            cur.execute(
                "INSERT INTO incident_evidence (incident_id, kind, reference, note) "
                "VALUES (%s,%s,%s,%s)",
                (incident_id, "investigation", ref,
                 f"cited by investigation {investigation_id}"),
            )

        cur.execute("UPDATE incidents SET investigated = TRUE WHERE incident_id = %s",
                    (incident_id,))
    store.commit()
    return investigation_id


def main() -> None:
    parser = argparse.ArgumentParser(description="Investigate an incident")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--incident", help="incident id")
    group.add_argument("--latest", action="store_true",
                       help="the most recent open incident")
    parser.add_argument("--model", default=None, help="override OLLAMA_MODEL")
    parser.add_argument("--max-tool-calls", type=int, default=12)
    parser.add_argument("--max-seconds", type=float, default=300.0)
    parser.add_argument("--dry-run", action="store_true",
                        help="do not write the investigation to the database")
    parser.add_argument("--json", action="store_true", help="print the full record")
    parser.add_argument("--force", action="store_true",
                        help="investigate even if already investigated")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    llm = get_client(model=args.model)
    try:
        if hasattr(llm, "check_ready"):
            llm.check_ready()
    except LLMError as exc:
        raise SystemExit(f"model not usable: {exc}")
    log.info("model: %s", llm.name)

    embedder = get_embedder()
    budget = Budget(max_tool_calls=args.max_tool_calls, max_seconds=args.max_seconds)

    with Store() as store:
        conn = store._conn
        incident_id = args.incident or latest_open_incident(conn)
        if not incident_id:
            raise SystemExit("no open incident to investigate")

        draft, investigated = load_incident(conn, incident_id)
        eligible, why = should_investigate(
            draft, already_investigated=investigated and not args.force
        )
        if not eligible:
            raise SystemExit(f"not investigating {incident_id}: {why}")

        log.info("investigating %s: %s", incident_id, draft.title)
        investigator = Investigator(
            conn, llm, embedder, budget=budget,
            now=datetime.now(timezone.utc),
            on_step=lambda s: log.info("  [%s] %s", s.phase, s.action),
        )
        result = investigator.investigate(draft, incident_id)

        print()
        print(result.report.to_text())
        print()
        print(f"spend: {result.spend}")

        if args.dry_run:
            log.info("dry run: nothing written")
        else:
            investigation_id = persist(store, incident_id, result)
            log.info("recorded investigation %s", investigation_id)

        if args.json:
            print(json.dumps(result.as_dict(), indent=2, default=str))


if __name__ == "__main__":
    main()
