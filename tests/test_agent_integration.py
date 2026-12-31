"""The agent loop against a real database, with a scripted model.

Real tools, real SQL, real evidence ledger -- but deterministic replies, so
the loop's behaviour is what is being tested, not the model's mood. Skipped
unless MAMSCN_TEST_DSN is set.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

psycopg = pytest.importorskip("psycopg")

from mamscn.agent.budget import Budget
from mamscn.agent.investigator import Investigator
from mamscn.agent.llm import LLMReply, ScriptedClient, ToolCall
from mamscn.detection.model import IncidentDraft, Symptom
from mamscn.knowledge.embed import HashingEmbedder
from mamscn.pipeline.schemas import NormalizedEvent, NormalizedMetric
from mamscn.pipeline.store import Store

DSN = os.getenv("MAMSCN_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="set MAMSCN_TEST_DSN to run")

DEVICE = "agent-switch-01"
NEIGHBOUR = "agent-router-01"
NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture(scope="module")
def seeded():
    store = Store(DSN)
    store.upsert_device(DEVICE, DEVICE, "127.0.0.1:11611", "generic")
    store.upsert_device(NEIGHBOUR, NEIGHBOUR, "127.0.0.1:11612", "generic")
    rows = []
    for i in range(8):
        at = NOW - timedelta(minutes=8 - i)
        rows.append(NormalizedMetric(
            device_id=DEVICE, observed_at=at,
            metric="interface.in_errors_per_sec", interface="11",
            value=float(i * 4), unit="packets_per_second", quality="valid",
            raw_oid="1.3.6.1.2.1.2.2.1.14.11", raw_value=str(i * 4),
            collector="test"))
    # Inside the window: the query is half-open, so a sample at exactly `end`
    # is correctly excluded and would not exercise the quality reporting.
    rows.append(NormalizedMetric(
        device_id=DEVICE, observed_at=NOW - timedelta(seconds=30),
        metric="interface.in_errors_per_sec",
        interface="11", value=None, quality="unavailable", collector="test"))
    store.write(rows, [NormalizedEvent(
        device_id=DEVICE, observed_at=NOW - timedelta(minutes=3),
        kind="poll.failed", severity="warning", message="timeout")])
    with store.cursor() as cur:
        cur.execute(
            "INSERT INTO device_links (device_id, local_interface, neighbor_id, "
            "remote_interface) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (DEVICE, "11", NEIGHBOUR, "1"))
    store.commit()
    yield store
    with store.cursor() as cur:
        cur.execute("DELETE FROM device_links WHERE device_id = ANY(%s)",
                    ([DEVICE, NEIGHBOUR],))
        for table in ("metrics", "events", "devices"):
            cur.execute(f"DELETE FROM {table} WHERE device_id = ANY(%s)",
                        ([DEVICE, NEIGHBOUR],))
    store.commit()
    store.close()


def draft():
    return IncidentDraft(
        device_id=DEVICE, title="Elevated interface errors", severity="warning",
        fingerprint="agent-fp-1",
        symptoms=[Symptom(
            device_id=DEVICE, detector="error_rate",
            summary="in_errors_per_sec above 1/s", started_at=NOW - timedelta(minutes=8),
            last_seen_at=NOW, severity="warning",
            metric="interface.in_errors_per_sec", interface="11")],
    )


def report_reply(payload: dict) -> LLMReply:
    return LLMReply(text=json.dumps(payload), input_tokens=100, output_tokens=50)


def run(seeded, replies, budget=None):
    investigator = Investigator(
        seeded._conn, ScriptedClient(replies), HashingEmbedder(),
        budget=budget or Budget(), now=NOW,
    )
    return investigator.investigate(draft(), incident_id=None)


# ------------------------------------------------------------ happy path
def test_tool_call_gathers_real_evidence(seeded):
    result = run(seeded, [
        LLMReply(tool_calls=[ToolCall("get_metrics", {
            "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
            "minutes_back": 15, "interface": "11"})], input_tokens=50,
            output_tokens=20),
        LLMReply(text="I have what I need."),
        report_reply({
            "likely_cause": "errors on the uplink",
            "confidence": "medium",
            "reasoning": "the error rate climbed steadily",
            "claims": [{
                "statement": "in_errors_per_sec rose over the window",
                "evidence_refs":
                    [f"metric:{DEVICE}:interface.in_errors_per_sec:11"],
            }],
            "recommended_checks": ["inspect the transceiver"],
        }),
    ])
    assert result.report.outcome == "concluded"
    assert result.report.citations == [
        f"metric:{DEVICE}:interface.in_errors_per_sec:11"]
    assert result.spend["tool_calls"] == 1
    assert any(e["kind"] == "metric" for e in result.evidence)


def test_evidence_description_records_sample_quality(seeded):
    result = run(seeded, [
        LLMReply(tool_calls=[ToolCall("get_metrics", {
            "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
            "minutes_back": 15})]),
        LLMReply(text="done"),
        report_reply({"likely_cause": "unknown", "claims": []}),
    ])
    description = result.evidence[0]["description"]
    # 9 samples, one of them unavailable: the ledger says so.
    assert "9 sample(s), 8 valid" in description


def test_runbook_search_adds_one_evidence_item_per_document(seeded):
    result = run(seeded, [
        LLMReply(tool_calls=[ToolCall("search_runbooks",
                                      {"query": "interface errors climbing"})]),
        LLMReply(text="done"),
        report_reply({"likely_cause": "unknown", "claims": []}),
    ])
    documents = [e for e in result.evidence if e["kind"] == "document"]
    assert documents, "expected runbook documents in the ledger"
    assert all(e["tool"] == "search_runbooks" for e in documents)


def test_neighbour_lookup_is_recorded(seeded):
    result = run(seeded, [
        LLMReply(tool_calls=[ToolCall("get_neighbors", {"device_id": DEVICE})]),
        LLMReply(text="done"),
        report_reply({"likely_cause": "unknown", "claims": []}),
    ])
    assert any(e["ref"] == f"topology:{DEVICE}" for e in result.evidence)


# ------------------------------------------------- bad model behaviour
def test_unknown_tool_is_refused_with_the_list_of_real_tools(seeded):
    result = run(seeded, [
        LLMReply(tool_calls=[ToolCall("reboot_device", {"device_id": DEVICE})]),
        LLMReply(text="understood"),
        report_reply({"likely_cause": "unknown", "claims": []}),
    ])
    assert result.spend["tool_errors"] == 1
    step = next(s for s in result.steps if s.action == "tool reboot_device")
    assert step.detail["ok"] is False


def test_malformed_arguments_are_refused_not_guessed(seeded):
    result = run(seeded, [
        LLMReply(tool_calls=[ToolCall("get_metrics", {
            "device_id": DEVICE, "metric": "Not A Metric Name",
            "minutes_back": 15})]),
        LLMReply(text="ok"),
        report_reply({"likely_cause": "unknown", "claims": []}),
    ])
    assert result.spend["tool_errors"] == 1
    assert result.evidence == []


def test_absurd_time_window_is_clamped_rather_than_failing(seeded):
    result = run(seeded, [
        LLMReply(tool_calls=[ToolCall("get_metrics", {
            "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
            "minutes_back": 999_999})]),
        LLMReply(text="ok"),
        report_reply({"likely_cause": "unknown", "claims": []}),
    ])
    assert result.spend["tool_errors"] == 0      # clamped to 1440, still useful


def test_invented_citation_is_stripped_against_real_evidence(seeded):
    result = run(seeded, [
        LLMReply(tool_calls=[ToolCall("get_metrics", {
            "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
            "minutes_back": 15})]),
        LLMReply(text="done"),
        report_reply({
            "likely_cause": "a cable fault",
            "confidence": "high",
            "reasoning": "...",
            "claims": [{"statement": "the cable is damaged",
                        "evidence_refs": ["metric:somewhere:else:-"]}],
            "recommended_checks": [],
        }),
    ])
    assert result.report.outcome == "inconclusive"
    assert result.report.hallucinated_refs == ["metric:somewhere:else:-"]


def test_unparseable_report_fails_cleanly(seeded):
    result = run(seeded, [
        LLMReply(text="I'm done"),              # no tools -> nudge
        LLMReply(text="still nothing"),         # no tools -> stop gathering
        LLMReply(text="not json at all"),       # the report turn
    ])
    assert result.report.outcome == "failed"
    assert "parseable" in result.report.reasoning


def test_model_that_cannot_be_reached_fails_rather_than_inconclusive(seeded):
    # Running out of replies stands in for the model being unreachable.
    result = run(seeded, [LLMReply(text="done"), LLMReply(text="done")])
    assert result.report.outcome == "failed"


def test_model_answering_with_no_tools_is_nudged_once(seeded):
    result = run(seeded, [
        LLMReply(text="It is obviously a broken cable."),
        LLMReply(tool_calls=[ToolCall("get_metrics", {
            "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
            "minutes_back": 15})]),
        LLMReply(text="now I have evidence"),
        report_reply({"likely_cause": "unknown", "claims": []}),
    ])
    assert any(s.action == "nudged for evidence" for s in result.steps)
    assert result.spend["tool_calls"] == 1


# ------------------------------------------------------------- budgets
def test_tool_budget_stops_the_investigation(seeded):
    call = ToolCall("get_metrics", {
        "device_id": DEVICE, "metric": "interface.in_errors_per_sec",
        "minutes_back": 15})
    result = run(seeded, [
        LLMReply(tool_calls=[call]),
        LLMReply(tool_calls=[call]),
        report_reply({"likely_cause": "unknown", "claims": []}),
    ], budget=Budget(max_tool_calls=2))
    assert result.stopped_because.startswith("budget")
    assert result.report.outcome == "budget_exhausted"
    assert result.spend["tool_calls"] <= 2


def test_steps_are_recorded_in_order_for_the_audit_trail(seeded):
    result = run(seeded, [
        LLMReply(tool_calls=[ToolCall("get_neighbors", {"device_id": DEVICE})]),
        LLMReply(text="done"),
        report_reply({"likely_cause": "unknown", "claims": []}),
    ])
    assert [s.ordinal for s in result.steps] == list(range(1, len(result.steps) + 1))
    assert result.steps[0].phase == "scope"
    assert result.steps[-1].phase == "verify"


def test_checkpoint_hook_sees_every_step(seeded):
    seen = []
    Investigator(
        seeded._conn, ScriptedClient([
            LLMReply(tool_calls=[ToolCall("get_neighbors", {"device_id": DEVICE})]),
            LLMReply(text="done"),
            report_reply({"likely_cause": "unknown", "claims": []}),
        ]), HashingEmbedder(), now=NOW, on_step=seen.append,
    ).investigate(draft())
    assert len(seen) >= 3


def test_the_agent_has_no_tool_that_can_change_anything(seeded):
    from mamscn.agent.toolbelt import TOOL_NAMES
    assert TOOL_NAMES == {"get_metrics", "search_events", "get_neighbors",
                          "search_runbooks"}
