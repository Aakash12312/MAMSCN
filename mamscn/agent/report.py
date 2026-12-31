"""The investigation's output, and the check that it is grounded.

The project's success criterion is that an operator can trace a reported cause
back to the original evidence. That is enforced here rather than requested in
a prompt: every claim names evidence refs, and `verify` checks each ref against
what the tools actually returned. A claim citing something that was never
retrieved is dropped and recorded as a hallucinated citation.

Verification is deliberately mechanical. Asking the model to check its own
citations would be asking the thing that invented a reference to notice it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .budget import EvidenceLedger

OUTCOMES = ("concluded", "inconclusive", "budget_exhausted", "failed")

# Ollama constrains generation to this schema, which is what makes a small
# model's final answer parseable at all.
REPORT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "likely_cause": {
            "type": "string",
            "description": "The most probable explanation, or 'unknown'.",
        },
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "reasoning": {
            "type": "string",
            "description": "Why the evidence supports this, in a few sentences.",
        },
        "claims": {
            "type": "array",
            "description": "Each statement of fact, with the evidence refs it rests on.",
            "items": {
                "type": "object",
                "properties": {
                    "statement": {"type": "string"},
                    "evidence_refs": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["statement", "evidence_refs"],
            },
        },
        "alternatives": {
            "type": "array",
            "description": "Other explanations not ruled out.",
            "items": {"type": "string"},
        },
        "recommended_checks": {
            "type": "array",
            "description": "What a human should verify. Never actions taken.",
            "items": {"type": "string"},
        },
        "missing_evidence": {
            "type": "array",
            "description": "What was needed but unavailable.",
            "items": {"type": "string"},
        },
    },
    "required": ["likely_cause", "confidence", "reasoning", "claims",
                 "recommended_checks"],
}


@dataclass
class Claim:
    statement: str
    evidence_refs: list[str] = field(default_factory=list)
    verified: bool = False
    unknown_refs: list[str] = field(default_factory=list)
    # True when every surviving citation is a document rather than an
    # observation of this network.
    document_only: bool = False


@dataclass
class Report:
    outcome: str = "inconclusive"
    likely_cause: str = "unknown"
    confidence: str = "low"
    reasoning: str = ""
    claims: list[Claim] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)
    recommended_checks: list[str] = field(default_factory=list)
    missing_evidence: list[str] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    hallucinated_refs: list[str] = field(default_factory=list)
    verification_notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_text(self) -> str:
        lines = [
            f"Outcome: {self.outcome}",
            f"Likely cause: {self.likely_cause}",
            f"Confidence: {self.confidence}",
            "",
            self.reasoning.strip(),
        ]
        if self.claims:
            lines += ["", "Evidence:"]
            for claim in self.claims:
                mark = "+" if claim.verified else "!"
                refs = ", ".join(claim.evidence_refs) or "no citation"
                lines.append(f"  {mark} {claim.statement}  [{refs}]")
        if self.alternatives:
            lines += ["", "Not ruled out:"] + [f"  - {a}" for a in self.alternatives]
        if self.recommended_checks:
            lines += ["", "Recommended checks (for a human):"]
            lines += [f"  - {c}" for c in self.recommended_checks]
        if self.missing_evidence:
            lines += ["", "Missing evidence:"] + [f"  - {m}" for m in self.missing_evidence]
        if self.verification_notes:
            lines += ["", "Verification:"] + [f"  ! {n}" for n in self.verification_notes]
        return "\n".join(lines)


def _as_str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(v) for v in value if str(v).strip()]
    return []


def parse_report(payload: dict[str, Any]) -> Report:
    """Build a Report from model output, tolerating missing or odd fields."""
    claims: list[Claim] = []
    for entry in payload.get("claims") or []:
        if isinstance(entry, dict):
            statement = str(entry.get("statement") or "").strip()
            refs = _as_str_list(entry.get("evidence_refs"))
        else:
            statement, refs = str(entry).strip(), []
        if statement:
            claims.append(Claim(statement=statement, evidence_refs=refs))

    confidence = str(payload.get("confidence") or "low").lower()
    if confidence not in ("low", "medium", "high"):
        confidence = "low"

    return Report(
        likely_cause=str(payload.get("likely_cause") or "unknown").strip() or "unknown",
        confidence=confidence,
        reasoning=str(payload.get("reasoning") or "").strip(),
        claims=claims,
        alternatives=_as_str_list(payload.get("alternatives")),
        recommended_checks=_as_str_list(payload.get("recommended_checks")),
        missing_evidence=_as_str_list(payload.get("missing_evidence")),
    )


def verify(report: Report, ledger: EvidenceLedger) -> Report:
    """Check every citation against the ledger and adjust the verdict.

    Rules, in order of how much they matter:

    * A ref the tools never returned is a hallucinated citation. It is removed
      from the claim and listed separately.
    * A claim whose only citations are documents is marked document_only. A
      runbook describes what a symptom usually means and a past incident
      describes a different outage; neither observes this one. This catches
      the failure a real run produced: the model explained the incident using
      details from a similar past incident, with citations that were perfectly
      valid and evidence that was about another network event entirely.
    * A claim left with no surviving refs is unverified.
    * If no claim survives, the investigation did not establish anything, so
      the outcome becomes inconclusive whatever the model asserted.
    * Confidence is capped by what is actually grounded. A model that says
      'high' while citing nothing gets 'low'.
    """
    cited: list[str] = []
    hallucinated: list[str] = []
    notes: list[str] = []

    for claim in report.claims:
        kept: list[str] = []
        for ref in claim.evidence_refs:
            if ref in ledger:
                kept.append(ref)
                if ref not in cited:
                    cited.append(ref)
            else:
                claim.unknown_refs.append(ref)
                if ref not in hallucinated:
                    hallucinated.append(ref)
        claim.evidence_refs = kept
        claim.verified = bool(kept)
        claim.document_only = bool(kept) and all(
            (ledger.get(ref).kind if ledger.get(ref) else "") == "document"
            for ref in kept
        )

    verified_claims = [c for c in report.claims if c.verified]
    observed_claims = [c for c in verified_claims if not c.document_only]

    if hallucinated:
        notes.append(
            f"{len(hallucinated)} citation(s) referred to evidence that was "
            f"never retrieved and were removed: {', '.join(hallucinated)}"
        )
    unverified = [c for c in report.claims if not c.verified]
    if unverified:
        notes.append(
            f"{len(unverified)} claim(s) carry no usable citation and are not "
            "supported by gathered evidence"
        )

    # A run that failed outright stays failed: "inconclusive" would say the
    # evidence did not support a cause, when in fact nothing was concluded
    # because the model or the loop broke.
    terminal = report.outcome in ("failed",)

    if not verified_claims and not terminal:
        report.outcome = "inconclusive"
        report.confidence = "low"
        notes.append(
            "no claim survived verification, so no cause is reported as "
            "established"
        )
        if report.likely_cause != "unknown":
            notes.append(
                f"the model proposed {report.likely_cause!r}; it is kept as an "
                "unsupported hypothesis, not a finding"
            )
    elif verified_claims and not terminal:
        report.outcome = "concluded"
        # Confidence has to be earned: one grounded claim is not 'high'.
        if report.confidence == "high" and len(verified_claims) < 2:
            report.confidence = "medium"
            notes.append(
                "confidence reduced to medium: fewer than two verified claims"
            )
        if not observed_claims:
            # Everything rests on documents: this is a hypothesis drawn from
            # what usually happens, not a finding about this incident.
            report.outcome = "inconclusive"
            report.confidence = "low"
            notes.append(
                "every claim rests only on runbook or past-incident text; "
                "no measurement or event from this incident supports the "
                "stated cause, so it is a hypothesis rather than a finding"
            )
        else:
            document_only = [c for c in verified_claims if c.document_only]
            if document_only:
                notes.append(
                    f"{len(document_only)} claim(s) rest only on document text; "
                    "a similar past incident suggests a cause, it does not "
                    "establish this one"
                )

    if len(ledger) == 0:
        notes.append("no evidence was gathered at all")

    report.citations = cited
    report.hallucinated_refs = hallucinated
    report.verification_notes = notes
    return report
