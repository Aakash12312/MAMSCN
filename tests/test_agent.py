"""The investigation loop, driven by a scripted model. No Ollama, no database
for the pure parts.

The loop's behaviour has to be deterministic to be testable at all: a real
local model answers differently every run. ScriptedClient supplies exactly the
replies each scenario needs.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mamscn.agent.budget import Budget, BudgetExceeded, EvidenceItem, EvidenceLedger, Spend
from mamscn.agent.investigator import should_investigate
from mamscn.agent.llm import LLMReply, ScriptedClient, ToolCall, _parse_tool_calls
from mamscn.agent.report import parse_report, verify
from mamscn.detection.model import IncidentDraft, Symptom

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def symptom(device="switch-01", detector="link_down", severity="critical"):
    return Symptom(
        device_id=device, detector=detector, summary=f"{detector} on {device}",
        started_at=NOW, last_seen_at=NOW + timedelta(minutes=2),
        severity=severity, metric="interface.oper_status", interface="11",
    )


def draft(severity="critical", symptoms=None):
    symptoms = symptoms if symptoms is not None else [symptom()]
    return IncidentDraft(device_id="switch-01", title="Interface down",
                         severity=severity, fingerprint="fp-1", symptoms=symptoms)


def ledger_with(*refs):
    ledger = EvidenceLedger()
    for ref in refs:
        ledger.add(EvidenceItem(ref=ref, kind="metric", tool="get_metrics",
                                description=f"evidence {ref}"))
    return ledger


# --------------------------------------------------------------- trigger
def test_critical_incident_is_eligible():
    ok, _ = should_investigate(draft())
    assert ok


def test_already_investigated_incident_is_skipped():
    ok, why = should_investigate(draft(), already_investigated=True)
    assert not ok and "already" in why


def test_low_severity_is_skipped():
    ok, why = should_investigate(draft(severity="info"))
    assert not ok and "severity" in why


def test_incident_without_symptoms_is_skipped():
    ok, why = should_investigate(draft(symptoms=[]))
    assert not ok and "no symptoms" in why


# ---------------------------------------------------------------- budget
def test_spend_within_budget_does_not_raise():
    Spend(tool_calls=1, turns=1).check(Budget())


def test_tool_call_budget_stops_the_loop():
    with pytest.raises(BudgetExceeded) as err:
        Spend(tool_calls=12).check(Budget(max_tool_calls=12))
    assert "tool call budget" in err.value.reason


def test_token_budget_stops_the_loop():
    with pytest.raises(BudgetExceeded):
        Spend(input_tokens=40_000, output_tokens=25_000).check(Budget(max_tokens=60_000))


def test_repeated_tool_errors_stop_the_loop():
    # A tool that keeps failing is not progress.
    with pytest.raises(BudgetExceeded) as err:
        Spend(tool_errors=5).check(Budget(max_tool_errors=5))
    assert "failed tool calls" in err.value.reason


def test_spend_reports_totals():
    spend = Spend(tool_calls=3, input_tokens=100, output_tokens=50)
    assert spend.as_dict()["total_tokens"] == 150


# ---------------------------------------------------------------- ledger
def test_ledger_deduplicates_and_keeps_order():
    ledger = ledger_with("a", "b", "a")
    assert ledger.refs() == ["a", "b"]
    assert len(ledger) == 2


def test_catalogue_lists_citable_refs():
    assert "evidence a" in ledger_with("a").catalogue()


def test_empty_catalogue_says_so():
    assert "no evidence" in EvidenceLedger().catalogue()


# ------------------------------------------------------- tool call parsing
def test_tool_calls_with_dict_arguments():
    calls = _parse_tool_calls([
        {"function": {"name": "get_metrics", "arguments": {"device_id": "s1"}}}
    ])
    assert calls[0].name == "get_metrics"
    assert calls[0].arguments == {"device_id": "s1"}


def test_tool_calls_with_json_string_arguments():
    calls = _parse_tool_calls([
        {"function": {"name": "get_metrics", "arguments": '{"device_id": "s1"}'}}
    ])
    assert calls[0].arguments == {"device_id": "s1"}


def test_unparseable_arguments_become_empty_not_a_crash():
    # The loop then refuses the call and tells the model why.
    calls = _parse_tool_calls([
        {"function": {"name": "get_metrics", "arguments": "{not json"}}
    ])
    assert calls[0].arguments == {}


# ------------------------------------------------------------ verification
def test_claims_citing_real_evidence_are_verified():
    report = parse_report({
        "likely_cause": "failing transceiver", "confidence": "medium",
        "reasoning": "errors climbed on one port",
        "claims": [{"statement": "errors rose", "evidence_refs": ["a"]},
                   {"statement": "neighbour clean", "evidence_refs": ["b"]}],
        "recommended_checks": ["check the cable"],
    })
    verified = verify(report, ledger_with("a", "b"))
    assert verified.outcome == "concluded"
    assert all(c.verified for c in verified.claims)
    assert verified.hallucinated_refs == []


def test_invented_citations_are_stripped_and_recorded():
    report = parse_report({
        "likely_cause": "bad cable", "confidence": "high",
        "reasoning": "...",
        "claims": [{"statement": "errors rose", "evidence_refs": ["a", "made-up"]}],
        "recommended_checks": [],
    })
    verified = verify(report, ledger_with("a"))
    assert verified.hallucinated_refs == ["made-up"]
    assert verified.claims[0].evidence_refs == ["a"]
    assert verified.claims[0].unknown_refs == ["made-up"]
    assert any("never retrieved" in n for n in verified.verification_notes)


def test_a_report_citing_nothing_real_is_inconclusive():
    report = parse_report({
        "likely_cause": "definitely a dead switch", "confidence": "high",
        "reasoning": "I am sure",
        "claims": [{"statement": "switch is dead", "evidence_refs": ["invented"]}],
        "recommended_checks": [],
    })
    verified = verify(report, ledger_with("a"))
    assert verified.outcome == "inconclusive"
    assert verified.confidence == "low"
    # The hypothesis survives, but demoted -- it is not reported as a finding.
    assert verified.likely_cause == "definitely a dead switch"
    assert any("unsupported hypothesis" in n for n in verified.verification_notes)


def test_claims_with_no_citation_at_all_are_unverified():
    report = parse_report({
        "likely_cause": "x", "confidence": "low", "reasoning": "",
        "claims": [{"statement": "something happened", "evidence_refs": []}],
        "recommended_checks": [],
    })
    verified = verify(report, ledger_with("a"))
    assert verified.outcome == "inconclusive"
    assert any("no usable citation" in n for n in verified.verification_notes)


def test_high_confidence_needs_more_than_one_verified_claim():
    report = parse_report({
        "likely_cause": "bad port", "confidence": "high", "reasoning": "",
        "claims": [{"statement": "errors rose", "evidence_refs": ["a"]}],
        "recommended_checks": [],
    })
    verified = verify(report, ledger_with("a"))
    assert verified.confidence == "medium"
    assert any("reduced to medium" in n for n in verified.verification_notes)


def test_empty_ledger_is_noted():
    verified = verify(parse_report({"likely_cause": "unknown", "claims": []}),
                      EvidenceLedger())
    assert any("no evidence was gathered" in n for n in verified.verification_notes)


def test_parse_tolerates_a_bare_string_claim():
    report = parse_report({"likely_cause": "x", "claims": ["just a sentence"]})
    assert report.claims[0].statement == "just a sentence"
    assert report.claims[0].evidence_refs == []


def test_parse_defaults_an_invalid_confidence_to_low():
    assert parse_report({"confidence": "absolute"}).confidence == "low"


def test_report_text_marks_unverified_claims():
    report = verify(parse_report({
        "likely_cause": "x", "confidence": "low", "reasoning": "r",
        "claims": [{"statement": "grounded", "evidence_refs": ["a"]},
                   {"statement": "floating", "evidence_refs": []}],
        "recommended_checks": ["check it"],
    }), ledger_with("a"))
    text = report.to_text()
    assert "+ grounded" in text
    assert "! floating" in text
    assert "Recommended checks (for a human)" in text


# ------------------------------------------------------------- llm client
def test_scripted_client_replays_in_order():
    client = ScriptedClient([LLMReply(text="first"), LLMReply(text="second")])
    assert client.chat([]).text == "first"
    assert client.chat([]).text == "second"


def test_scripted_client_records_what_it_was_asked():
    client = ScriptedClient([LLMReply(text="x")])
    client.chat([{"role": "user", "content": "hi"}], tools=[
        {"type": "function", "function": {"name": "get_metrics"}}
    ])
    assert client.calls[0]["tools"] == ["get_metrics"]


def test_reply_knows_whether_it_wants_tools():
    assert LLMReply(tool_calls=[ToolCall("get_metrics", {})]).wants_tools
    assert not LLMReply(text="done").wants_tools


# ------------------------------------- documents are not observations
def _mixed_ledger():
    ledger = EvidenceLedger()
    ledger.add(EvidenceItem(ref="metric:sw:errors:11", kind="metric",
                            tool="get_metrics", description="errors on sw"))
    ledger.add(EvidenceItem(ref="rb-interface-errors", kind="document",
                            tool="search_runbooks", description="runbook"))
    ledger.add(EvidenceItem(ref="inc-2026-014", kind="document",
                            tool="search_runbooks", description="past incident"))
    return ledger


def test_a_cause_resting_only_on_documents_is_not_a_finding():
    """The failure a real llama3.2 run produced: a valid-looking conclusion
    built entirely from a similar past incident."""
    report = parse_report({
        "likely_cause": "uplink transceiver",
        "confidence": "medium",
        "reasoning": "a past incident looked like this",
        "claims": [{
            "statement": "the transceiver is failing",
            "evidence_refs": ["rb-interface-errors", "inc-2026-014"],
        }],
        "recommended_checks": ["check the transceiver"],
    })
    verified = verify(report, _mixed_ledger())
    assert verified.outcome == "inconclusive"
    assert verified.confidence == "low"
    assert verified.claims[0].document_only is True
    assert any("hypothesis rather than a finding" in n
               for n in verified.verification_notes)


def test_a_claim_citing_a_measurement_counts_as_observed():
    report = parse_report({
        "likely_cause": "rising errors on the uplink",
        "confidence": "medium", "reasoning": "",
        "claims": [{"statement": "errors rose",
                    "evidence_refs": ["metric:sw:errors:11"]}],
        "recommended_checks": [],
    })
    verified = verify(report, _mixed_ledger())
    assert verified.outcome == "concluded"
    assert verified.claims[0].document_only is False


def test_mixed_claims_keep_the_finding_but_flag_the_document_only_ones():
    report = parse_report({
        "likely_cause": "uplink fault", "confidence": "medium", "reasoning": "",
        "claims": [
            {"statement": "errors rose", "evidence_refs": ["metric:sw:errors:11"]},
            {"statement": "this resembles a past outage",
             "evidence_refs": ["inc-2026-014"]},
        ],
        "recommended_checks": [],
    })
    verified = verify(report, _mixed_ledger())
    assert verified.outcome == "concluded"
    assert any("rest only on document text" in n
               for n in verified.verification_notes)
