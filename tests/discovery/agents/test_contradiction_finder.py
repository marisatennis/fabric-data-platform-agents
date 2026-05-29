"""Tests for the ContradictionFinder agent (#55685).

The LLM detection itself is mocked; we test that findings become open questions
carrying both sources, that nothing else is mutated (never resolves), idempotent
dedup against existing open questions, and the BaseAgent entry point.
"""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.discovery.agents import ContradictionFinder
from data_platform_agents.discovery.agents.extraction import (
    ExtractedRequirement,
    ExtractionResult,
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

URL = "https://sp/t.vtt"
CITE = {"type": "transcript", "sharepoint_url": URL, "timestamp": "00:01:00.000", "quote": "finance is the source"}


def catalog_with_story() -> RequirementsCatalog:
    return RequirementsCatalog(
        frontmatter=CatalogFrontmatter(
            template_version="0.2", template_type="requirements-catalog",
            engagement=EngagementMeta(client="M", project="P", start_date=date(2026, 5, 1)),
            phase="sources_quality"),
        use_cases=[UseCase(id="UC-001", title="Sourcing", audience="x",
                           sponsor=Owner(name="s", role="r"), success_criteria="c")],
        user_stories=[UserStory(id="US-003", story="CRM is the source of truth for clients",
                                use_case="UC-001", owner=Owner(name="o", role="r"),
                                source=[TranscriptCitation(sharepoint_url=URL, timestamp="00:00:30.000",
                                                           quote="CRM is the master")])],
    )


def extraction() -> ExtractionResult:
    return ExtractionResult(
        engagement_id="ENG", artifact_kind="transcript", artifact_ref=URL,
        prompt_version="x", model="gpt-test",
        stated_requirements=[ExtractedRequirement(
            id="REQ-1", text="finance system is the source of truth for clients",
            citation=TranscriptCitation(sharepoint_url=URL, timestamp="00:01:00.000",
                                        quote="finance is the source"))],
    )


@pytest.fixture
def mock_runtime():
    rt = MagicMock()
    rt.get_agent_config = MagicMock(return_value={"model": "gpt-5.4-test"})
    rt.call_model = AsyncMock(return_value={"content": '{"findings": []}'})
    return rt


def _finding(rt, **over):
    f = {
        "kind": "requirement-vs-requirement",
        "question": "Is the client source of truth the CRM or the finance system?",
        "severity": "high", "suggested_phase": None, "confidence": 0.9,
        "side_a": {"description": "CRM is the source of truth", "catalog_ref": "US-003"},
        "side_b": {"description": "finance system is the source", "citation": CITE},
    }
    f.update(over)
    rt.call_model.return_value = {"content": json.dumps({"findings": [f]})}


@pytest.mark.asyncio
async def test_no_contradiction_returns_empty(mock_runtime):
    agent = ContradictionFinder(mock_runtime)
    cat, rep = await agent.find(extraction(), catalog=catalog_with_story())
    assert rep.findings == [] and rep.open_questions_added == []
    assert len(cat.open_questions) == 0


@pytest.mark.asyncio
async def test_contradiction_becomes_open_question_with_both_sources(mock_runtime):
    _finding(mock_runtime)
    agent = ContradictionFinder(mock_runtime)
    cat, rep = await agent.find(extraction(), catalog=catalog_with_story())
    assert rep.open_questions_added == ["OQ-001"]
    oq = cat.open_questions[0]
    assert oq.status == "open"
    # both sides appear in surfaced_from (the killer-feature requirement)
    assert "US-003" in oq.surfaced_from
    assert "finance is the source" in oq.surfaced_from
    assert "CONTRADICTION" in oq.surfaced_from


@pytest.mark.asyncio
async def test_never_mutates_existing_items(mock_runtime):
    _finding(mock_runtime)
    cat0 = catalog_with_story()
    agent = ContradictionFinder(mock_runtime)
    cat, rep = await agent.find(extraction(), catalog=cat0)
    # the existing story is untouched (finder only appends open questions)
    us = next(s for s in cat.user_stories if s.id == "US-003")
    assert us.story == "CRM is the source of truth for clients"
    assert us.superseded_by is None


@pytest.mark.asyncio
async def test_idempotent_against_existing_open_question(mock_runtime):
    _finding(mock_runtime)
    agent = ContradictionFinder(mock_runtime)
    cat, _ = await agent.find(extraction(), catalog=catalog_with_story())
    # run again on the now-updated catalog -> same question already open -> skip
    _finding(mock_runtime)
    cat2, rep2 = await agent.find(extraction(), catalog=cat)
    assert rep2.open_questions_added == []
    assert rep2.skipped_existing
    assert len([q for q in cat2.open_questions]) == 1


@pytest.mark.asyncio
async def test_writes_to_repo(mock_runtime, tmp_path):
    from data_platform_agents.discovery.repo import EngagementRepo
    repo = EngagementRepo(tmp_path)
    repo.write_catalog(catalog_with_story(), writer="seed")
    _finding(mock_runtime)
    agent = ContradictionFinder(mock_runtime)
    await agent.find(extraction(), catalog=repo.read_catalog(), repo=repo)
    assert any("CRM or the finance" in q.question for q in repo.read_catalog().open_questions)


@pytest.mark.asyncio
async def test_execute_requires_catalog(mock_runtime):
    from data_platform_agents.core.base_agent import AgentContext, AgentStatus
    agent = ContradictionFinder(mock_runtime)
    ctx = AgentContext(workflow_id="wf")
    ctx.artifacts["extraction_result"] = extraction()
    res = await agent.execute("find", ctx)
    assert res.status == AgentStatus.FAILED  # no catalog / repo_root
