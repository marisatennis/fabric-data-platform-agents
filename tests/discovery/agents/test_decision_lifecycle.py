"""Tests for the deterministic ADR lifecycle state machine (#55683)."""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.discovery.agents.decision_lifecycle import (
    apply_supersession,
    can_transition,
    transition,
)
from data_platform_agents.discovery.guards import GuardViolation
from data_platform_agents.discovery.schemas import (
    DecisionApprover,
    DecisionRecord,
    MeetingEvidence,
    Owner,
)

PROPOSED = date(2026, 5, 1)
DECIDED = date(2026, 5, 2)


def decision(status="proposed", **kw) -> DecisionRecord:
    base = dict(
        id="D-0001", title="CRM is system of record", template_version="0.1",
        status=status, date_proposed=PROPOSED,
        proposer=Owner(name="Alex", role="Head of Advice"),
        approver=DecisionApprover(name="Priya", role="business", email="priya@client.com"),
    )
    base.update(kw)
    return DecisionRecord(**base)


def evidence() -> MeetingEvidence:
    return MeetingEvidence(meeting_id="M1", timestamp="00:05:00", speaker="Priya",
                           quote="Yes, approved — CRM is the system of record.")


# ----- transition table ---------------------------------------------------


@pytest.mark.parametrize("frm,to,ok", [
    ("proposed", "approved", True),
    ("proposed", "rejected", True),
    ("proposed", "superseded", True),
    ("approved", "superseded", True),
    ("approved", "rejected", False),
    ("approved", "proposed", False),   # reopen needs the flag
    ("rejected", "approved", False),   # terminal
    ("superseded", "approved", False), # terminal
])
def test_can_transition(frm, to, ok):
    assert can_transition(frm, to) is ok


def test_reopen_allowed_with_flag():
    assert can_transition("approved", "proposed", allow_reopen=True) is True


# ----- approve ------------------------------------------------------------


def test_approve_requires_evidence():
    with pytest.raises(GuardViolation, match="approval_evidence"):
        transition(decision(), "approved", date_decided=DECIDED)


def test_approve_requires_date_decided():
    with pytest.raises(GuardViolation, match="date_decided"):
        transition(decision(), "approved", approval_evidence=[evidence()])


def test_approve_succeeds_with_evidence_and_date():
    d = transition(decision(), "approved", date_decided=DECIDED, approval_evidence=[evidence()])
    assert d.status == "approved"
    assert d.date_decided == DECIDED
    assert len(d.approval_evidence) == 1


# ----- supersede ----------------------------------------------------------


def test_supersede_requires_target():
    with pytest.raises(GuardViolation, match="superseded_by"):
        transition(decision(), "superseded")


def test_supersede_sets_target():
    d = transition(decision(), "superseded", superseded_by="D-0002")
    assert d.status == "superseded" and d.superseded_by == "D-0002"


def test_cannot_supersede_by_self():
    with pytest.raises(GuardViolation, match="itself"):
        transition(decision(), "superseded", superseded_by="D-0001")


def test_apply_supersession_cascade():
    old = decision(status="approved", date_decided=DECIDED, approval_evidence=[evidence()])
    out = apply_supersession(old, "D-0007")
    assert out.status == "superseded" and out.superseded_by == "D-0007"


# ----- illegal transitions ------------------------------------------------


def test_illegal_transition_raises():
    rej = decision(status="rejected")
    with pytest.raises(GuardViolation, match="illegal transition"):
        transition(rej, "approved", date_decided=DECIDED, approval_evidence=[evidence()])


def test_reopen_blocked_without_flag():
    appr = decision(status="approved", date_decided=DECIDED, approval_evidence=[evidence()])
    with pytest.raises(GuardViolation, match="reopen requires"):
        transition(appr, "proposed")
    # with the flag it works
    out = transition(appr, "proposed", allow_reopen=True)
    assert out.status == "proposed"
