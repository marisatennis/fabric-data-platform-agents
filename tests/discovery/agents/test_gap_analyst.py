"""Tests for the gap-analyst sub-agent (#55686).

detect_gaps is pure (the phase checklist) and tested directly; the agent layer
(LLM agenda/email drafting + drafts-only guard) is tested with a mock runtime.
"""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.discovery.agents import GapAnalyst, detect_gaps
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    DataQualityFinding,
    EngagementMeta,
    Owner,
    RequirementsCatalog,
    Source,
    TranscriptCitation,
    UseCase,
    UserStory,
)

URL = "https://sp/t.vtt"


def cat(phase="use_case", **kw) -> RequirementsCatalog:
    base = dict(frontmatter=CatalogFrontmatter(
        template_version="0.2", template_type="requirements-catalog",
        engagement=EngagementMeta(client="M", project="P", start_date=date(2026, 5, 1)),
        phase=phase))
    base.update(kw)
    return RequirementsCatalog(**base)


def owner(name="Maria"):
    return Owner(name=name, role="Ops", email="maria@client.com")


def src(id="S-001", bo="TBD", to="TBD", do="TBD", access=None):
    return Source(id=id, name=f"sys {id}", business_owner=owner(bo), technical_owner=owner(to),
                  data_owner=owner(do), access_method=access)


# ----- deterministic gap detection ----------------------------------------


def test_use_case_phase_flags_tbd_sponsor_and_no_stories():
    c = cat("use_case", use_cases=[UseCase(id="UC-001", title="Board", audience="Board",
                                           sponsor=Owner(name="TBD", role="sponsor"),
                                           success_criteria="x")])
    gaps = detect_gaps(c, "use_case")
    kinds = {g.kind for g in gaps}
    assert "missing_owner" in kinds      # TBD sponsor
    assert "no_user_stories" in kinds    # UC with no stories


def test_owner_gap_on_user_story():
    c = cat("use_case",
            use_cases=[UseCase(id="UC-001", title="B", audience="a", sponsor=owner(), success_criteria="c")],
            user_stories=[UserStory(id="US-001", story="x", use_case="UC-001",
                                    owner=Owner(name="TBD", role="r"))])
    gaps = detect_gaps(c, "use_case")
    assert any(g.kind == "missing_owner" and g.item_ref == "US-001" for g in gaps)


def test_data_custodians_phase_requires_source_owners_and_access():
    c = cat("data_custodians", sources=[src(bo="TBD", to="TBD", do="TBD", access=None)])
    gaps = detect_gaps(c, "data_custodians")
    # three missing owners + missing access method
    assert sum(1 for g in gaps if g.kind == "missing_owner" and g.item_ref == "S-001") == 3
    assert any(g.kind == "missing_source_detail" and "access" in g.description for g in gaps)


def test_sources_quality_phase_flags_missing_dq():
    c = cat("sources_quality", sources=[src(bo="A", to="B", do="C", access="API")])
    gaps = detect_gaps(c, "sources_quality")
    assert any(g.kind == "missing_dq_findings" and g.item_ref == "S-001" for g in gaps)
    # once a DQ finding exists, the gap is gone
    c2 = cat("sources_quality", sources=[src(bo="A", to="B", do="C", access="API")],
             data_quality_findings=[DataQualityFinding(id="DQ-001", source_id="S-001",
                 issue="nulls", severity="medium", owner=owner(), remediation="fix")])
    assert not any(g.kind == "missing_dq_findings" for g in detect_gaps(c2, "sources_quality"))


def test_design_refinement_phase_flags_missing_design():
    gaps = detect_gaps(cat("design_refinement"), "design_refinement")
    assert any(g.kind == "missing_design" for g in gaps)


def test_open_questions_are_gaps_in_any_phase():
    from data_platform_agents.discovery.schemas import OpenQuestion
    c = cat("use_case", open_questions=[OpenQuestion(id="OQ-001", question="Who owns fees?",
            surfaced_from="transcript", phase_to_resolve_in="data_custodians")])
    gaps = detect_gaps(c, "use_case")
    assert any(g.kind == "open_question" and g.item_ref == "OQ-001" for g in gaps)


def test_superseded_story_not_flagged():
    c = cat("use_case",
            use_cases=[UseCase(id="UC-001", title="B", audience="a", sponsor=owner(), success_criteria="c")],
            user_stories=[UserStory(id="US-001", story="old", use_case="UC-001",
                                    owner=Owner(name="TBD", role="r"), superseded_by="US-002"),
                          UserStory(id="US-002", story="new", use_case="UC-001", owner=owner())])
    gaps = detect_gaps(c, "use_case")
    assert not any(g.item_ref == "US-001" for g in gaps)   # retired story is ignored


# ----- agent layer --------------------------------------------------------


@pytest.fixture
def mock_runtime():
    r = MagicMock()
    r.get_agent_config = MagicMock(return_value={"model": "gpt-5.4-test"})
    r.call_model = AsyncMock(return_value={"content": '{"agenda_markdown":"## Agenda\\n1. x","emails":[]}'})
    return r


@pytest.mark.asyncio
async def test_analyse_produces_agenda_and_drafts(mock_runtime):
    c = cat("data_custodians", sources=[src()])
    mock_runtime.call_model.return_value = {"content": json.dumps({
        "agenda_markdown": "## Agenda\n1. Assign owners for S-001",
        "emails": [{"to_name": "Maria", "to_email": "maria@client.com",
                    "subject": "Source owners for S-001", "body": "Could you confirm the owners?",
                    "about_refs": ["S-001"]}]})}
    agent = GapAnalyst(mock_runtime)
    report = await agent.analyse(c)
    assert report.phase == "data_custodians"
    assert report.gaps  # detected deterministically
    assert "Agenda" in report.agenda_markdown
    assert len(report.email_drafts) == 1 and report.email_drafts[0].about_refs == ["S-001"]


@pytest.mark.asyncio
async def test_no_gaps_no_llm_call(mock_runtime):
    # a complete use_case-phase catalog: UC w/ sponsor + a story w/ owner, no OQs
    c = cat("use_case",
            use_cases=[UseCase(id="UC-001", title="B", audience="a", sponsor=owner(), success_criteria="c")],
            user_stories=[UserStory(id="US-001", story="x", use_case="UC-001", owner=owner())])
    agent = GapAnalyst(mock_runtime)
    report = await agent.analyse(c)
    assert report.gaps == []
    mock_runtime.call_model.assert_not_called()   # no gaps -> no LLM spend


@pytest.mark.asyncio
async def test_emails_pass_drafts_only_guard(mock_runtime):
    # The guard is wired; drafts always pass. (A send would raise GuardViolation.)
    c = cat("data_custodians", sources=[src()])
    mock_runtime.call_model.return_value = {"content": json.dumps({
        "agenda_markdown": "## A", "emails": [{"to_name": "Maria", "subject": "s", "body": "b"}]})}
    agent = GapAnalyst(mock_runtime)
    report = await agent.analyse(c)
    assert len(report.email_drafts) == 1
    # sanity: the policy refuses sends
    from data_platform_agents.discovery.guards import DraftsOnlyEmailPolicy, GuardViolation
    with pytest.raises(GuardViolation):
        DraftsOnlyEmailPolicy().check(kind="send", recipient="x", subject="y")
