"""The investigation loop.

An explicit state machine rather than a framework. The proposal allows either,
and at this size the phases are clearer as code than as a graph: there are
seven of them, they run in order, and the only loop is gather/hypothesize.

    1 trigger    -- is this worth investigating, and is it allowed to run?
    2 scope      -- which devices, which window, which symptoms? (no model)
    3-5 gather   -- the model calls read-only tools; evidence is recorded
    6 verify     -- citations are checked against what the tools returned
    7 report     -- structured output, with an explicit inconclusive outcome

Every step is recorded as it happens, so an investigation that crashes or is
cancelled leaves a partial trail rather than nothing.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

import psycopg

from ..detection.model import IncidentDraft, Symptom
from ..knowledge.embed import Embedder
from . import prompts
from .budget import Budget, BudgetExceeded, EvidenceLedger, Spend
from .llm import LLMClient, LLMError, LLMReply
from .report import REPORT_SCHEMA, Report, parse_report, verify
from .toolbelt import Toolbelt, tool_schemas

log = logging.getLogger("mamscn.agent")


@dataclass
class Step:
    """One recorded action. The audit trail and the checkpoint."""
    ordinal: int
    phase: str
    action: str
    detail: dict[str, Any] = field(default_factory=dict)
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class Investigation:
    incident_id: str | None
    report: Report
    steps: list[Step]
    spend: dict[str, Any]
    evidence: list[dict[str, Any]]
    model: str
    stopped_because: str = "completed"

    def as_dict(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "model": self.model,
            "stopped_because": self.stopped_because,
            "report": self.report.as_dict(),
            "spend": self.spend,
            "steps": [vars(s) for s in self.steps],
            "evidence": self.evidence,
        }


def should_investigate(
    draft: IncidentDraft, already_investigated: bool = False
) -> tuple[bool, str]:
    """Phase 1. Cheap, deterministic, and deliberately not the model's call.

    Letting the model decide what deserves investigating would spend tokens to
    decide whether to spend tokens.
    """
    if already_investigated:
        return False, "incident has already been investigated"
    if draft.severity not in ("warning", "critical"):
        return False, f"severity {draft.severity!r} is below the threshold"
    if not draft.symptoms:
        return False, "incident has no symptoms to investigate"
    return True, "eligible"


class Investigator:
    def __init__(
        self,
        conn: psycopg.Connection,
        llm: LLMClient,
        embedder: Embedder,
        budget: Budget | None = None,
        now: datetime | None = None,
        on_step: Callable[[Step], None] | None = None,
    ) -> None:
        self._conn = conn
        self._llm = llm
        self._embedder = embedder
        self._budget = budget or Budget()
        self._now = now or datetime.now(timezone.utc)
        # Checkpoint hook: the runner persists each step as it is recorded.
        self._on_step = on_step

    # ----------------------------------------------------------------- run
    def investigate(
        self, draft: IncidentDraft, incident_id: str | None = None
    ) -> Investigation:
        ledger = EvidenceLedger()
        spend = Spend()
        steps: list[Step] = []
        toolbelt = Toolbelt(self._conn, self._embedder, ledger, self._now)
        stopped = "completed"

        def record(phase: str, action: str, **detail: Any) -> None:
            step = Step(len(steps) + 1, phase, action, detail)
            steps.append(step)
            if self._on_step:
                self._on_step(step)

        # ---- phase 2: scope (no model) ----
        symptom_lines = [_describe(s) for s in draft.symptoms]
        record("scope", "scoped incident",
               devices=sorted({s.device_id for s in draft.symptoms}),
               symptoms=len(draft.symptoms))

        brief = prompts.incident_brief(draft, symptom_lines)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": prompts.SYSTEM},
            {"role": "user", "content": brief},
        ]
        schemas = tool_schemas()

        # ---- phases 3-5: gather, hypothesize, retrieve ----
        try:
            while True:
                spend.check(self._budget)
                spend.turns += 1

                reply = self._ask(messages, schemas, spend, record)
                if reply is None:
                    stopped = "model_error"
                    break

                if not reply.wants_tools:
                    if len(ledger) == 0 and spend.turns == 1:
                        # A first answer with no evidence is a guess. Ask once.
                        record("gather", "nudged for evidence")
                        messages.append({"role": "assistant",
                                         "content": reply.text or ""})
                        messages.append({"role": "user",
                                         "content": prompts.NUDGE_NO_TOOLS})
                        continue
                    record("gather", "model stopped calling tools",
                           evidence=len(ledger))
                    messages.append({"role": "assistant", "content": reply.text or ""})
                    break

                messages.append({
                    "role": "assistant",
                    "content": reply.text or "",
                    "tool_calls": [
                        {"function": {"name": c.name, "arguments": c.arguments}}
                        for c in reply.tool_calls
                    ],
                })

                for call in reply.tool_calls:
                    spend.check(self._budget)
                    spend.tool_calls += 1
                    output, ok = toolbelt.run(call.name, call.arguments)
                    if not ok:
                        spend.tool_errors += 1
                    record("gather", f"tool {call.name}",
                           arguments=call.arguments, ok=ok,
                           output_chars=len(output))
                    messages.append({
                        "role": "tool",
                        "tool_name": call.name,
                        "name": call.name,
                        "content": output,
                    })

        except BudgetExceeded as exc:
            stopped = f"budget: {exc.reason}"
            record("gather", "budget exhausted", reason=exc.reason)
            log.info("investigation stopped: %s", exc.reason)

        # ---- phase 7: report ----
        report = self._write_report(brief, ledger, spend, record)

        # ---- phase 6: verify (applied to the report, before it is returned) ----
        report = verify(report, ledger)

        # Outcome precedence, most informative first. Why the run stopped
        # explains more than what the report happened to contain: a report
        # that could not be written because the budget ran out is a budget
        # outcome, not a mystery failure.
        if stopped == "model_error":
            report.outcome = "failed"
        elif stopped.startswith("budget") and report.outcome != "concluded":
            report.outcome = "budget_exhausted"
        record("verify", "verified citations",
               cited=len(report.citations),
               hallucinated=len(report.hallucinated_refs),
               outcome=report.outcome)

        return Investigation(
            incident_id=incident_id,
            report=report,
            steps=steps,
            spend=spend.as_dict(),
            evidence=[
                {"ref": i.ref, "kind": i.kind, "tool": i.tool,
                 "description": i.description}
                for i in ledger.items()
            ],
            model=self._llm.name,
            stopped_because=stopped,
        )

    # ------------------------------------------------------------- helpers
    def _ask(
        self,
        messages: list[dict[str, Any]],
        schemas: list[dict[str, Any]],
        spend: Spend,
        record: Callable[..., None],
    ) -> LLMReply | None:
        try:
            reply = self._llm.chat(messages, tools=schemas)
        except LLMError as exc:
            record("gather", "model error", error=str(exc))
            log.error("model call failed: %s", exc)
            return None
        spend.input_tokens += reply.input_tokens
        spend.output_tokens += reply.output_tokens
        return reply

    def _write_report(
        self,
        incident_brief: str,
        ledger: EvidenceLedger,
        spend: Spend,
        record: Callable[..., None],
    ) -> Report:
        """Final turn: no tools, schema-constrained output.

        The transcript is NOT resent. Replaying every tool result makes the
        last turn the most expensive one, and on a small local model that is
        what pushes it past its timeout -- the first real run of this loop
        timed out here with 3.2k tokens of history. The report only needs the
        incident and the evidence that was gathered, both of which are a known
        size, so this turn costs roughly the same no matter how long the
        investigation ran.
        """
        request = [
            {"role": "system", "content": prompts.SYSTEM},
            {"role": "user", "content": incident_brief},
            {"role": "user", "content": prompts.evidence_digest(ledger)},
            {"role": "user", "content": prompts.report_request(ledger.catalogue())},
        ]
        try:
            reply = self._llm.chat(request, tools=None, response_schema=REPORT_SCHEMA)
        except LLMError as exc:
            record("report", "model error", error=str(exc))
            return Report(outcome="failed", reasoning=f"the model failed: {exc}")

        spend.input_tokens += reply.input_tokens
        spend.output_tokens += reply.output_tokens

        try:
            payload = json.loads(reply.text)
        except (json.JSONDecodeError, TypeError):
            record("report", "unparseable report", text=reply.text[:500])
            return Report(
                outcome="failed",
                reasoning="the model did not return a parseable report",
            )
        if not isinstance(payload, dict):
            record("report", "report was not an object")
            return Report(outcome="failed",
                          reasoning="the model's report was not an object")

        record("report", "report written", claims=len(payload.get("claims") or []))
        return parse_report(payload)


def _describe(symptom: Symptom) -> str:
    return (
        f"{symptom.detector} on {symptom.device_id}"
        f"{f' interface {symptom.interface}' if symptom.interface != '-' else ''}: "
        f"{symptom.summary} (severity {symptom.severity}, "
        f"from {symptom.started_at.isoformat()} to {symptom.last_seen_at.isoformat()})"
    )
