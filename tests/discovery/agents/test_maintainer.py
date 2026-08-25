"""Tests for the CatalogMaintainer agent (#55684).

The merge discipline is tested directly in test_catalog_merge.py. Here we test
the agent layer: prompt-driven proposal parsing via a mocked runtime, the
in-memory and repo-backed maintain() paths, and the BaseAgent entry point.
"""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.discovery.agents import CatalogMaintainer
from data_platform_agents.discovery.agents.extraction import (
    ExtractedRequirement,
    ExtractionResult,
)
from data_platform_agents.discovery.repo import EngagementRepo
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    EngagementMeta,
    Owner,
    RequirementsCatalog,
    TranscriptCitation,
    UseCase,
    UserStory,
)

URL = "https://sp/t.vtt"
CITE = {"type": "transcript", "sharepoint_url": URL, "timestamp": "00:01:00.000", "quote": "q"}


def empty_catalog() -> RequirementsCatalog:
    return RequirementsCatalog(frontmatter=CatalogFrontmatter(
        template_version="0.2", template_type="requirements-catalog",
        engagement=EngagementMeta(client="Meridian", project="DP", start_date=date(2026, 5, 1)),
        phase="use_case"))


def extraction() -> ExtractionResult:
    return ExtractionResult(
        engagement_id="ENG-1", artifact_kind="transcript", artifact_ref=URL,
        prompt_version="x", model="gpt-test",
        stated_requirements=[ExtractedRequirement(
            id="REQ-1", text="board pack by region",
            citation=TranscriptCitation(sharepoint_url=URL, timestamp="00:01:00.000", quote="q"))],
    )


@pytest.fixture
def mock_runtime():
    rt = MagicMock()
    rt.get_agent_config = MagicMock(return_value={"model": "gpt-5.4-test"})
    rt.call_model = AsyncMock(return_value={"content": "{}"})
    return rt


def _reply(rt, payload: dict):
    rt.call_model.return_value = {"content": json.dumps(payload), "usage": {}}


@pytest.mark.asyncio
async def test_maintain_in_memory_adds_story(mock_runtime):
    _reply(mock_runtime, {"requirements": [{
        "classification": "new", "kind": "stated", "story": "Board pack by region",
        "use_case_title": "Board reporting", "owner_name": "Alex", "owner_role": "Head",
        "citation": CITE}]})
    agent = CatalogMaintainer(mock_runtime)
    cat, rep = await agent.maintain(extraction(), catalog=empty_catalog())
    assert [s.id for s in cat.user_stories] == ["US-001"]
    assert cat.user_stories[0].owner.name == "Alex"
    assert rep.added == ["UC-001", "US-001"] or set(rep.added) == {"UC-001", "US-001"}


@pytest.mark.asyncio
async def test_maintain_refines_existing(mock_runtime):
    cat0 = empty_catalog()
    cat0.use_cases.append(UseCase(id="UC-001", title="Board reporting", audience="Board",
                                  sponsor=Owner(name="P", role="Sponsor"), success_criteria="c"))
    cat0.user_stories.append(UserStory(id="US-001", story="board pack", use_case="UC-001",
                                       owner=Owner(name="A", role="r")))
    _reply(mock_runtime, {"requirements": [{
        "classification": "refines", "target_id": "US-001", "kind": "stated",
        "story": "board pack by region and adviser", "use_case_title": "Board reporting",
        "citation": CITE}]})
    agent = CatalogMaintainer(mock_runtime)
    cat, rep = await agent.maintain(extraction(), catalog=cat0)
    old = next(s for s in cat.user_stories if s.id == "US-001")
    assert old.superseded_by == "US-002"
    assert rep.superseded == [("US-001", "US-002")]


@pytest.mark.asyncio
async def test_semantic_restatement_targets_existing_story_instead_of_adding(mock_runtime):
    """Different wording should classify against the live story, not create a row."""
    cat0 = empty_catalog()
    cat0.use_cases.append(UseCase(
        id="UC-001", title="Board reporting", audience="Board",
        sponsor=Owner(name="P", role="Sponsor"), success_criteria="c"))
    cat0.user_stories.append(UserStory(
        id="US-001",
        story="Provide a monthly regional performance pack to directors",
        use_case="UC-001", owner=Owner(name="A", role="r")))
    _reply(mock_runtime, {"requirements": [{
        "classification": "duplicate", "target_id": "US-001", "kind": "stated",
        "story": "Board members need results split by region each month",
        "use_case_title": "Board reporting", "citation": CITE}]})

    cat, report = await CatalogMaintainer(mock_runtime).maintain(
        extraction(), catalog=cat0)

    prompt = mock_runtime.call_model.call_args.kwargs["messages"][1]["content"]
    assert "US-001" in prompt
    assert "monthly regional performance pack" in prompt
    assert [story.id for story in cat.user_stories] == ["US-001"]
    # #58345 changed confirmed-duplicate handling from skip to citation-merge,
    # so the restatement is consolidated onto US-001 (merged), not skipped.
    assert report.merged and report.merged[0][0] == "US-001"
    assert report.skipped_duplicates == []


@pytest.mark.asyncio
async def test_invalid_classification_target_is_dropped_before_merge(mock_runtime):
    """A hallucinated target ID must not be converted into a new requirement."""
    _reply(mock_runtime, {"requirements": [{
        "classification": "duplicate", "target_id": "US-999",
        "story": "Board pack by region", "use_case_title": "Board reporting",
        "citation": CITE}]})

    cat, report = await CatalogMaintainer(mock_runtime).maintain(
        extraction(), catalog=empty_catalog())

    assert cat.user_stories == []
    assert report.added == []


@pytest.mark.asyncio
async def test_malformed_proposal_is_dropped_not_fatal(mock_runtime):
    # one good, one missing required 'story'
    _reply(mock_runtime, {"requirements": [
        {"classification": "new", "story": "ok", "use_case_title": "U", "citation": CITE},
        {"classification": "new", "use_case_title": "U", "citation": CITE},  # no story -> dropped
    ]})
    agent = CatalogMaintainer(mock_runtime)
    cat, rep = await agent.maintain(extraction(), catalog=empty_catalog())
    assert len(cat.user_stories) == 1  # only the valid one applied


@pytest.mark.asyncio
async def test_maintain_writes_to_repo(mock_runtime, tmp_path):
    repo = EngagementRepo(tmp_path)
    repo.write_catalog(empty_catalog(), writer="seed")  # seed so read_catalog works
    _reply(mock_runtime, {"requirements": [{
        "classification": "new", "kind": "stated", "story": "Board pack by region",
        "use_case_title": "Board reporting", "citation": CITE}],
        "open_questions": [{"classification": "new", "question": "Who owns fees?",
                            "citation": CITE}]})
    agent = CatalogMaintainer(mock_runtime)
    cat, rep = await agent.maintain(extraction(), repo=repo)
    # persisted and re-readable
    reread = repo.read_catalog()
    assert any(s.story == "Board pack by region" for s in reread.user_stories)
    assert any(q.question == "Who owns fees?" for q in reread.open_questions)
    # write log recorded the maintainer write with input hashes + note
    entries = repo.writelog.read()
    maint = [e for e in entries if e.writer == agent.name]
    assert maint and maint[-1].input_hashes and "added=" in (maint[-1].note or "")


@pytest.mark.asyncio
async def test_execute_requires_extraction_result(mock_runtime):
    agent = CatalogMaintainer(mock_runtime)
    res = await agent.execute("maintain", AgentContext(workflow_id="wf"))
    assert res.status == AgentStatus.FAILED
    assert "extraction_result" in res.error
