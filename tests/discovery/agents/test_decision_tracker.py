"""Tests for the DecisionTracker agent (#55683).

Lifecycle rules are tested in test_decision_lifecycle.py. Here: drafting
proposed ADRs from an extraction (mocked LLM) with repo persistence and
idempotency, the approve/supersede repo round-trips, and the approval trigger.
"""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.discovery.agents import DecisionTracker
from data_platform_agents.discovery.agents.extraction import (
    ExtractedDecision,
    ExtractionResult,
)
from data_platform_agents.discovery.repo import EngagementRepo
from data_platform_agents.discovery.schemas import DecisionApprover, MeetingEvidence

URL = "https://sp/t.vtt"
CITE = {"type": "transcript", "sharepoint_url": URL, "timestamp": "00:01:00.000", "quote": "q"}
TODAY = date(2026, 5, 29)


def extraction(*summaries) -> ExtractionResult:
    return ExtractionResult(
        engagement_id="ENG", artifact_kind="transcript", artifact_ref=URL,
        prompt_version="x", model="gpt-test",
        decisions=[ExtractedDecision(id=f"DEC-{i}", summary=s, decided_by="Alex",
                                     citation=CITE) for i, s in enumerate(summaries)],
    )


@pytest.fixture
def mock_runtime():
    rt = MagicMock()
    rt.get_agent_config = MagicMock(return_value={"model": "gpt-5.4-test"})
    rt.call_model = AsyncMock(return_value={"content": '{"drafts": []}'})
    return rt


def _drafts(rt, drafts):
    rt.call_model.return_value = {"content": json.dumps({"drafts": drafts})}


@pytest.mark.asyncio
async def test_draft_creates_proposed_adrs(mock_runtime, tmp_path):
    repo = EngagementRepo(tmp_path)
    _drafts(mock_runtime, [{"index": 0, "title": "Use CRM as system of record",
                            "body": "## Context\nx\n## Decision\nCRM is SoR"}])
    agent = DecisionTracker(mock_runtime)
    report = await agent.draft_from_extraction(
        extraction("CRM is the system of record"), repo=repo, today=TODAY)
    assert report.proposed == ["D-0001"]
    rec, body = repo.read_decision("D-0001")
    assert rec.status == "proposed" and rec.title == "Use CRM as system of record"
    assert rec.date_proposed == TODAY and rec.proposer.name == "Alex"
    assert "## Decision" in body


@pytest.mark.asyncio
async def test_draft_falls_back_when_llm_empty(mock_runtime, tmp_path):
    repo = EngagementRepo(tmp_path)
    mock_runtime.call_model.return_value = {"content": "no json here"}
    agent = DecisionTracker(mock_runtime)
    report = await agent.draft_from_extraction(
        extraction("Defer fee ownership"), repo=repo, today=TODAY)
    rec, body = repo.read_decision(report.proposed[0])
    assert rec.title == "Defer fee ownership"   # fell back to the summary
    assert "## Decision" in body


@pytest.mark.asyncio
async def test_draft_is_idempotent(mock_runtime, tmp_path):
    repo = EngagementRepo(tmp_path)
    _drafts(mock_runtime, [{"index": 0, "title": "CRM is the system of record", "body": "x"}])
    agent = DecisionTracker(mock_runtime)
    await agent.draft_from_extraction(extraction("CRM is the system of record"), repo=repo, today=TODAY)
    # same decision again -> skipped, no second ADR
    r2 = await agent.draft_from_extraction(extraction("CRM is the system of record"), repo=repo, today=TODAY)
    assert r2.proposed == [] and r2.skipped == ["CRM is the system of record"]
    assert len(repo.list_decisions()) == 1


@pytest.mark.asyncio
async def test_dedup_when_title_differs_from_summary(mock_runtime, tmp_path):
    # Regression: the LLM rewrites the summary into a different title. A second
    # ingest of the same decision must NOT create a duplicate ADR.
    repo = EngagementRepo(tmp_path)
    agent = DecisionTracker(mock_runtime)
    summary = "Treat the CRM as the single source of truth"
    title = "Use the CRM as the system of record for the client-adviser relationship"
    _drafts(mock_runtime, [{"index": 0, "title": title, "body": "x"}])
    r1 = await agent.draft_from_extraction(extraction(summary), repo=repo, today=TODAY)
    assert r1.proposed == ["D-0001"]
    # run 2: same summary; model drafts the same title and flags duplicate_of
    _drafts(mock_runtime, [{"index": 0, "title": title, "body": "x", "duplicate_of": title}])
    r2 = await agent.draft_from_extraction(extraction(summary), repo=repo, today=TODAY)
    assert r2.proposed == []                      # no duplicate created
    assert len(repo.list_decisions()) == 1


@pytest.mark.asyncio
async def test_affects_requirements_linked(mock_runtime, tmp_path):
    repo = EngagementRepo(tmp_path)
    _drafts(mock_runtime, [{"index": 0, "title": "Drop the AUM flag", "body": "x"}])
    agent = DecisionTracker(mock_runtime)
    await agent.draft_from_extraction(
        extraction("Drop the 10% AUM flag"), repo=repo, today=TODAY,
        affects_by_summary={"Drop the 10% AUM flag": ["US-002"]})
    rec, _ = repo.read_decision("D-0001")
    assert rec.affects_requirements == ["US-002"]


@pytest.mark.asyncio
async def test_id_allocation_continues(mock_runtime, tmp_path):
    repo = EngagementRepo(tmp_path)
    _drafts(mock_runtime, [{"index": 0, "title": "First", "body": "x"}])
    agent = DecisionTracker(mock_runtime)
    await agent.draft_from_extraction(extraction("First"), repo=repo, today=TODAY)
    _drafts(mock_runtime, [{"index": 0, "title": "Second", "body": "y"}])
    r2 = await agent.draft_from_extraction(extraction("Second"), repo=repo, today=TODAY)
    assert r2.proposed == ["D-0002"]


@pytest.mark.asyncio
async def test_approve_round_trip(mock_runtime, tmp_path):
    repo = EngagementRepo(tmp_path)
    agent = DecisionTracker(mock_runtime)
    _drafts(mock_runtime, [{"index": 0, "title": "CRM SoR", "body": "x"}])
    await agent.draft_from_extraction(extraction("CRM SoR"), repo=repo, today=TODAY)
    ev = MeetingEvidence(meeting_id="M1", timestamp="00:05:00", speaker="Priya",
                         quote="Approved.")
    approver = DecisionApprover(name="Priya", role="business", email="priya@client.com")
    rec = agent.approve("D-0001", repo=repo, approval_evidence=[ev],
                        date_decided=date(2026, 5, 30), approver=approver)
    assert rec.status == "approved"
    reread, _ = repo.read_decision("D-0001")
    assert reread.status == "approved" and reread.approver.name == "Priya"
    assert reread.approval_evidence[0].quote == "Approved."


@pytest.mark.asyncio
async def test_approve_refuses_placeholder_approver(mock_runtime, tmp_path):
    # A proposed ADR carries a TBD placeholder approver; approving without
    # supplying a real one must be refused (defensibility).
    from data_platform_agents.discovery.guards import GuardViolation

    repo = EngagementRepo(tmp_path)
    agent = DecisionTracker(mock_runtime)
    _drafts(mock_runtime, [{"index": 0, "title": "CRM SoR", "body": "x"}])
    await agent.draft_from_extraction(extraction("CRM SoR"), repo=repo, today=TODAY)
    ev = MeetingEvidence(meeting_id="M1", timestamp="00:05:00", speaker="P", quote="ok")
    with pytest.raises(GuardViolation, match="placeholder approver"):
        agent.approve("D-0001", repo=repo, approval_evidence=[ev],
                      date_decided=date(2026, 5, 30))  # no approver passed


@pytest.mark.asyncio
async def test_request_approval_emits_trigger(mock_runtime, tmp_path):
    repo = EngagementRepo(tmp_path)
    agent = DecisionTracker(mock_runtime)
    _drafts(mock_runtime, [{"index": 0, "title": "CRM SoR", "body": "x"}])
    await agent.draft_from_extraction(extraction("CRM SoR"), repo=repo, today=TODAY)
    req = agent.request_approval("D-0001", repo=repo)
    assert req.decision_id == "D-0001" and req.title == "CRM SoR"
    # status unchanged — approval-capture gathers evidence first
    assert repo.read_decision("D-0001")[0].status == "proposed"
