"""Tests for the deterministic catalog merge engine (#55684).

Pure-function tests — no LLM, no I/O. Cover the discipline guarantees: add,
idempotency, refine->supersede, approved-protection, withdraw/contradict
flagging, ID allocation, and the schema gate.
"""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.discovery.agents.catalog_merge import (
    apply_proposals,
    retire_requirements_for_decision,
)
from data_platform_agents.discovery.agents.catalog_models import (
    CatalogProposals,
    OpenQuestionProposal,
    RequirementProposal,
)
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    DecisionApprover,
    DecisionRecord,
    EngagementMeta,
    MeetingEvidence,
    Owner,
    RequirementsCatalog,
    TranscriptCitation,
    UseCase,
    UserStory,
)

URL = "https://sp/transcript.vtt"


def cit(quote: str, ts: str = "00:01:00.000") -> TranscriptCitation:
    return TranscriptCitation(sharepoint_url=URL, timestamp=ts, quote=quote)


def _adr(id, title, *, status="proposed", date_decided=None, affects=None,
         approver_name="Priya") -> DecisionRecord:
    email = "tbd@tbd.tbd" if approver_name == "TBD" else "p@client.com"
    return DecisionRecord(
        id=id, title=title, template_version="0.1", status=status,
        date_proposed=date(2026, 5, 1), date_decided=date_decided,
        proposer=Owner(name="Alex", role="Head"),
        approver=DecisionApprover(name=approver_name, role="business", email=email),
        affects_requirements=affects or [],
        approval_evidence=([] if status != "approved" else [
            MeetingEvidence(meeting_id="M1", timestamp="00:01:00", speaker="Priya", quote="approved")]),
    )


def empty_catalog(phase="use_case") -> RequirementsCatalog:
    return RequirementsCatalog(
        frontmatter=CatalogFrontmatter(
            template_version="0.2",
            template_type="requirements-catalog",
            engagement=EngagementMeta(client="Meridian", project="DP", start_date=date(2026, 5, 1)),
            phase=phase,
        )
    )


def req(story, **kw) -> RequirementProposal:
    kw.setdefault("use_case_title", "Board reporting")
    kw.setdefault("citation", cit(story))
    return RequirementProposal(story=story, **kw)


# ----- add / use-case handling -------------------------------------------


def test_new_requirement_creates_story_and_use_case():
    cat, rep = apply_proposals(empty_catalog(), CatalogProposals(requirements=[req("Board pack by region")]))
    assert len(cat.user_stories) == 1
    assert len(cat.use_cases) == 1
    us = cat.user_stories[0]
    assert us.id == "US-001" and us.use_case == "UC-001"
    assert us.source[0].quote == "Board pack by region"
    assert us.owner.name == "TBD"  # best-effort placeholder
    assert set(rep.added) == {"US-001", "UC-001"}


def test_owner_inferred_when_provided():
    cat, _ = apply_proposals(empty_catalog(), CatalogProposals(
        requirements=[req("x", owner_name="Alex Hardy", owner_role="Head of Advice")]))
    assert cat.user_stories[0].owner.name == "Alex Hardy"
    assert cat.user_stories[0].owner.role == "Head of Advice"


def test_two_requirements_same_use_case_share_one():
    cat, rep = apply_proposals(empty_catalog(), CatalogProposals(requirements=[
        req("a", use_case_title="Board reporting", citation=cit("a")),
        req("b", use_case_title="Board reporting", citation=cit("b")),
    ]))
    assert len(cat.use_cases) == 1
    assert {s.use_case for s in cat.user_stories} == {"UC-001"}


# ----- idempotency --------------------------------------------------------


def test_idempotent_reapply_skips():
    props = CatalogProposals(requirements=[req("Board pack by region")])
    cat, _ = apply_proposals(empty_catalog(), props)
    cat2, rep2 = apply_proposals(cat, props)
    assert len(cat2.user_stories) == 1  # not duplicated
    assert rep2.added == []
    assert rep2.skipped_duplicates == ["US-001"]


# ----- refine -> supersede ------------------------------------------------


def test_refine_draft_supersedes_old_and_links():
    cat, _ = apply_proposals(empty_catalog(), CatalogProposals(requirements=[req("Board pack monthly")]))
    cat2, rep = apply_proposals(cat, CatalogProposals(requirements=[
        req("Board pack monthly by region and adviser", classification="refines", target_id="US-001",
            citation=cit("refined"))]))
    old = next(s for s in cat2.user_stories if s.id == "US-001")
    new = next(s for s in cat2.user_stories if s.id == "US-002")
    assert old.superseded_by == "US-002"          # retired, not deleted
    assert new.superseded_by is None              # current
    assert rep.superseded == [("US-001", "US-002")]
    # "current" view excludes the stale one
    current = [s for s in cat2.user_stories if s.superseded_by is None]
    assert [s.id for s in current] == ["US-002"]


def test_refine_missing_target_is_dropped():
    cat, rep = apply_proposals(empty_catalog(), CatalogProposals(requirements=[
        req("x", classification="refines", target_id="US-999")]))
    assert cat.user_stories == []
    assert rep.dropped and "not found" in rep.dropped[0].reason


# ----- approved protection ------------------------------------------------


def _catalog_with_approved_story() -> RequirementsCatalog:
    cat = empty_catalog()
    cat.use_cases.append(UseCase(id="UC-001", title="Board reporting", audience="Board",
                                 sponsor=Owner(name="Priya", role="Sponsor"),
                                 success_criteria="signed off", status="approved",
                                 source=[cit("uc")]))
    cat.user_stories.append(UserStory(id="US-001", story="Board pack by region", use_case="UC-001",
                                      owner=Owner(name="Alex", role="Head"), status="approved",
                                      source=[cit("approved story")]))
    return cat


def test_refine_approved_is_blocked_without_adr():
    cat = _catalog_with_approved_story()
    cat2, rep = apply_proposals(cat, CatalogProposals(requirements=[
        req("Board pack by region and channel", classification="refines", target_id="US-001",
            citation=cit("new"))]))
    approved = next(s for s in cat2.user_stories if s.id == "US-001")
    assert approved.superseded_by is None          # untouched
    assert approved.story == "Board pack by region"
    assert rep.superseded == []
    assert rep.dropped and "approved" in rep.dropped[0].reason and "ADR" in rep.dropped[0].reason


# ----- withdraw / contradict flagging -------------------------------------


def test_withdraw_is_flagged_not_applied():
    cat, _ = apply_proposals(empty_catalog(), CatalogProposals(requirements=[req("daily refresh")]))
    cat2, rep = apply_proposals(cat, CatalogProposals(requirements=[
        req("we no longer need daily refresh", classification="withdraws", target_id="US-001")]))
    assert len(cat2.user_stories) == 1            # nothing added
    assert cat2.user_stories[0].superseded_by is None  # not auto-retired
    assert rep.flagged_withdrawals and rep.flagged_withdrawals[0].target_id == "US-001"


def test_contradict_is_flagged_not_applied():
    cat, _ = apply_proposals(empty_catalog(), CatalogProposals(requirements=[req("CRM is the source")]))
    cat2, rep = apply_proposals(cat, CatalogProposals(requirements=[
        req("finance system is the source", classification="contradicts", target_id="US-001")]))
    assert len(cat2.user_stories) == 1
    assert rep.flagged_contradictions and rep.flagged_contradictions[0].target_id == "US-001"
    assert rep.flagged_contradictions[0].proposed_text == "finance system is the source"


# ----- open questions & decisions -----------------------------------------


def test_open_question_added_and_deduped():
    props = CatalogProposals(open_questions=[OpenQuestionProposal(
        question="Which system owns fee data?", blocking=True, citation=cit("fee"))])
    cat, rep = apply_proposals(empty_catalog(), props)
    assert len(cat.open_questions) == 1
    assert cat.open_questions[0].id == "OQ-001"
    assert "transcript" in cat.open_questions[0].surfaced_from
    cat2, rep2 = apply_proposals(cat, props)
    assert len(cat2.open_questions) == 1
    assert rep2.skipped_duplicates == ["OQ-001"]


def test_retire_requirements_for_decision_links_to_real_adr_id():
    # the staleness fix, re-homed: retirement references a REAL ADR id (D-0001),
    # passed by the workflow after the decision tracker created the ADR.
    cat, _ = apply_proposals(empty_catalog(), CatalogProposals(requirements=[req("flag advisers with >10% AUM drop")]))
    assert cat.user_stories[0].id == "US-001"
    cat2, retired = retire_requirements_for_decision(cat, "D-0001", ["US-001"])
    assert retired == ["US-001"]
    s = next(x for x in cat2.user_stories if x.id == "US-001")
    assert s.superseded_by == "D-0001"                       # linked to the real ADR
    assert [x.id for x in cat2.user_stories if x.superseded_by is None] == []


def test_retire_leaves_approved_requirement_untouched():
    cat = _catalog_with_approved_story()  # US-001 approved
    cat2, retired = retire_requirements_for_decision(cat, "D-0001", ["US-001"])
    assert retired == []
    assert next(s for s in cat2.user_stories if s.id == "US-001").superseded_by is None


def test_retire_unknown_requirement_is_skipped():
    cat, retired = retire_requirements_for_decision(empty_catalog(), "D-0001", ["US-999"])
    assert retired == []


def test_decision_index_projects_adr_records():
    # decision_log_index is a faithful projection of the tracker's ADRs — never
    # an independent allocation.
    cat = empty_catalog()
    adrs = [_adr("D-0001", "CRM is system of record", status="approved",
                 date_decided=date(2026, 5, 2), affects=["US-002"]),
            _adr("D-0002", "Defer fee ownership", status="proposed", approver_name="TBD")]
    cat2, _ = apply_proposals(cat, CatalogProposals(), decision_records=adrs)
    idx = cat2.decision_log_index
    assert [d.id for d in idx] == ["D-0001", "D-0002"]        # ADR ids, not minted
    assert idx[0].status == "approved" and idx[0].approver == "Priya" and idx[0].affects == ["US-002"]
    assert idx[1].status == "proposed" and idx[1].approver is None  # TBD approver -> None


def test_decision_index_replaces_stale_rows():
    # a prior index is regenerated, not appended to
    cat = empty_catalog()
    cat, _ = apply_proposals(cat, CatalogProposals(), decision_records=[_adr("D-0001", "Old")])
    cat, _ = apply_proposals(cat, CatalogProposals(), decision_records=[_adr("D-0001", "Old"), _adr("D-0002", "New")])
    assert [d.id for d in cat.decision_log_index] == ["D-0001", "D-0002"]


# ----- id allocation continues from existing -----------------------------


def test_id_allocation_continues_from_max():
    cat = empty_catalog()
    cat.use_cases.append(UseCase(id="UC-007", title="Existing", audience="a",
                                 sponsor=Owner(name="s", role="r"), success_criteria="c"))
    cat.user_stories.append(UserStory(id="US-042", story="existing", use_case="UC-007",
                                      owner=Owner(name="o", role="r")))
    cat2, _ = apply_proposals(cat, CatalogProposals(requirements=[req("new one", use_case_title="Fresh")]))
    assert any(s.id == "US-043" for s in cat2.user_stories)
    assert any(u.id == "UC-008" for u in cat2.use_cases)
