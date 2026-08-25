"""Tests for the approval-capture sub-agent (#55688).

LLM judgment is mocked; we test the integrity rules (verbatim quote must be in
the artifact; structured fields derived from the artifact), the email and
meeting paths, the proposed->approved transition with real approver, and the
refusal to finalize without a real approver.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.discovery.agents import ApprovalCapture
from data_platform_agents.discovery.normalizers import NormalizedEmail, NormalizedTranscript
from data_platform_agents.discovery.normalizers.transcript import TranscriptTurn
from data_platform_agents.discovery.repo import EngagementRepo
from data_platform_agents.discovery.schemas import DecisionApprover, DecisionRecord, Owner

TODAY = date(2026, 5, 30)


def proposed_decision(approver_name="TBD") -> DecisionRecord:
    return DecisionRecord(
        id="D-0001", title="Use the CRM as system of record", template_version="0.1",
        status="proposed", date_proposed=date(2026, 5, 1),
        proposer=Owner(name="Alex", role="Head"),
        approver=DecisionApprover(name=approver_name, role="business",
                                  email="tbd@tbd.tbd" if approver_name == "TBD" else "p@client.com"),
    )


def seed(tmp_path, approver_name="TBD") -> EngagementRepo:
    repo = EngagementRepo(tmp_path)
    repo.write_decision(proposed_decision(approver_name), "## Decision\nx", writer="seed")
    return repo


def email(body, frm="priya@client.com") -> NormalizedEmail:
    return NormalizedEmail(message_id="<m1@client.com>", from_address=frm,
                           to_addresses=["c@delivery-partner.com"], subject="Re: CRM decision",
                           sent_at=datetime(2026, 5, 30, 9, 0, tzinfo=timezone.utc), body_text=body)


def transcript(turns) -> NormalizedTranscript:
    return NormalizedTranscript(source_path="t.vtt", turns=[
        TranscriptTurn(speaker=s, start=st, end=st, text=tx) for s, st, tx in turns])


@pytest.fixture
def rt():
    r = MagicMock()
    r.get_agent_config = MagicMock(return_value={"model": "gpt-5.4-test"})
    r.call_model = AsyncMock(return_value={"content": '{"verdict":"not_approved","quote":""}'})
    return r


def _judge(r, **kw):
    payload = {"verdict": "approved", "quote": "", "approver_name": None, "approver_role": None}
    payload.update(kw)
    r.call_model.return_value = {"content": json.dumps(payload)}


# ----- email path ---------------------------------------------------------


@pytest.mark.asyncio
async def test_email_approval_writes_approved_adr(rt, tmp_path):
    repo = seed(tmp_path)
    body = "Yes, approved — let's use the CRM as the system of record. Priya"
    _judge(rt, quote="Yes, approved — let's use the CRM as the system of record.",
           approver_name="Priya Shah", approver_role="business")
    agent = ApprovalCapture(rt)
    res = await agent.capture_from_email(email(body), repo=repo, decision_id="D-0001", today=TODAY)
    assert res.verdict == "approved" and res.written is True
    rec, _ = repo.read_decision("D-0001")
    assert rec.status == "approved"
    assert rec.approval_evidence[0].type == "email"
    assert rec.approval_evidence[0].message_id == "<m1@client.com>"   # from the artifact
    assert rec.approver.email == "priya@client.com"                   # from the artifact
    assert rec.date_decided == TODAY


@pytest.mark.asyncio
async def test_email_fabricated_quote_rejected(rt, tmp_path):
    repo = seed(tmp_path)
    # model claims approval with a quote that is NOT in the email
    _judge(rt, quote="I hereby approve everything", approver_name="Priya")
    agent = ApprovalCapture(rt)
    res = await agent.capture_from_email(email("Let me think about it."), repo=repo,
                                         decision_id="D-0001", today=TODAY)
    assert res.verdict == "ambiguous" and res.written is False
    assert "not found verbatim" in res.reason
    assert repo.read_decision("D-0001")[0].status == "proposed"   # unchanged


@pytest.mark.asyncio
async def test_email_not_approved(rt, tmp_path):
    repo = seed(tmp_path)
    rt.call_model.return_value = {"content": '{"verdict":"not_approved","quote":""}'}
    agent = ApprovalCapture(rt)
    res = await agent.capture_from_email(email("Still reviewing."), repo=repo,
                                         decision_id="D-0001", today=TODAY)
    assert res.verdict == "not_approved" and not res.written


# ----- meeting path -------------------------------------------------------


@pytest.mark.asyncio
async def test_meeting_approval_derives_timestamp_and_speaker(rt, tmp_path):
    repo = seed(tmp_path, approver_name="Priya")   # ADR has a real approver
    turns = [("Alex", "00:01:00.000", "Shall we lock in the CRM as system of record?"),
             ("Priya", "00:01:15.000", "Yes, agreed, approved — the CRM is the system of record.")]
    _judge(rt, quote="Yes, agreed, approved — the CRM is the system of record.")
    agent = ApprovalCapture(rt)
    res = await agent.capture_from_meeting(transcript(turns), repo=repo, decision_id="D-0001",
                                           today=TODAY, meeting_id="MTG-7", sharepoint_url="https://sp/m.vtt")
    assert res.verdict == "approved" and res.written is True
    rec, _ = repo.read_decision("D-0001")
    ev = rec.approval_evidence[0]
    assert ev.type == "meeting"
    assert ev.timestamp == "00:01:15.000" and ev.speaker == "Priya"   # derived from the matched turn
    assert rec.status == "approved"


@pytest.mark.asyncio
async def test_meeting_approval_without_real_approver_not_finalized(rt, tmp_path):
    repo = seed(tmp_path, approver_name="TBD")   # placeholder approver, none supplied
    turns = [("Priya", "00:02:00.000", "Approved, the CRM is the system of record.")]
    _judge(rt, quote="Approved, the CRM is the system of record.")
    agent = ApprovalCapture(rt)
    res = await agent.capture_from_meeting(transcript(turns), repo=repo, decision_id="D-0001",
                                           today=TODAY, meeting_id="MTG-7")
    assert res.verdict == "approved" and res.written is False
    assert res.evidence is not None and "no real approver" in res.reason
    assert repo.read_decision("D-0001")[0].status == "proposed"   # not finalized
