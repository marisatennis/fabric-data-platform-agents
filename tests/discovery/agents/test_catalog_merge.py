"""Tests for the deterministic catalog merge engine (#55684).

Pure-function tests — no LLM, no I/O. Cover the discipline guarantees: add,
idempotency, refine->supersede, approved-protection, withdraw/contradict
flagging, ID allocation, and the schema gate.
"""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.discovery.agents.catalog_merge import apply_proposals
from data_platform_agents.discovery.agents.catalog_models import (
    CatalogProposals,
    DecisionProposal,
    OpenQuestionProposal,
    RequirementProposal,
)
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    EngagementMeta,
    Owner,
    RequirementsCatalog,
    TranscriptCitation,
    UseCase,
    UserStory,
)

URL = "https://sp/transcript.vtt"


def cit(quote: str, ts: str = "00:01:00.000") -> TranscriptCitation:
    return TranscriptCitation(sharepoint_url=URL, timestamp=ts, quote=quote)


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


def test_decision_retires_descoped_draft_requirement():
    # the staleness gap: a decision that de-scopes a requirement must retire it
    cat, _ = apply_proposals(empty_catalog(), CatalogProposals(requirements=[req("flag advisers with >10% AUM drop")]))
    assert cat.user_stories[0].id == "US-001"
    cat2, rep = apply_proposals(cat, CatalogProposals(decisions=[DecisionProposal(
        title="Drop the 10% AUM drop flag from scope", decision_state="agreed",
        summary="de-scoped this phase", removes_requirement_ids=["US-001"], citation=cit("drop"))]))
    retired = next(s for s in cat2.user_stories if s.id == "US-001")
    assert retired.superseded_by == "D-0001"          # retired, linked to the decision
    assert rep.retired_by_decision == [("US-001", "D-0001")]
    dec = cat2.decision_log_index[0]
    assert dec.affects == ["US-001"]
    assert [s.id for s in cat2.user_stories if s.superseded_by is None] == []  # nothing stale left


def test_decision_cannot_retire_approved_requirement_without_adr():
    cat = _catalog_with_approved_story()  # US-001 approved
    cat2, rep = apply_proposals(cat, CatalogProposals(decisions=[DecisionProposal(
        title="Remove board pack by region", decision_state="agreed",
        summary="x", removes_requirement_ids=["US-001"], citation=cit("rm"))]))
    assert next(s for s in cat2.user_stories if s.id == "US-001").superseded_by is None  # untouched
    assert rep.retired_by_decision == []
    assert rep.dropped and "approved" in rep.dropped[0].reason


def test_decision_removes_unknown_requirement_is_noted():
    cat, rep = apply_proposals(empty_catalog(), CatalogProposals(decisions=[DecisionProposal(
        title="Drop X", decision_state="agreed", summary="x",
        removes_requirement_ids=["US-999"], citation=cit("x"))]))
    assert rep.dropped and "not a known user story" in rep.dropped[0].reason
    assert len(cat.decision_log_index) == 1  # decision still recorded


def test_decision_added_with_state_as_status():
    cat, rep = apply_proposals(empty_catalog(), CatalogProposals(decisions=[DecisionProposal(
        title="CRM is system of record", decision_state="agreed", summary="agreed in kickoff",
        decided_by="Alex", citation=cit("crm"))]))
    assert len(cat.decision_log_index) == 1
    d = cat.decision_log_index[0]
    assert d.id == "D-0001" and d.status == "agreed" and d.approver == "Alex"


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
