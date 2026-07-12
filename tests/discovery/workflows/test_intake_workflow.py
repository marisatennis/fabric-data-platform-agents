"""Tests for the discovery_intake workflow (#55689).

These test orchestration — that the six stages run in order against one repo,
that a stage failure stops the run and is reported, and that the structured
summary is produced. Per-agent behaviour is covered by each agent's own tests;
the live integration run proves the real chain.
"""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.discovery.repo import EngagementRepo
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    EngagementMeta,
    RequirementsCatalog,
)
from data_platform_agents.discovery.workflows import DiscoveryIntakeWorkflow

VTT = """WEBVTT

00:00:01.000 --> 00:00:05.000
<v Alex>We need the board pack by region, monthly.
"""
URL = "https://sp/kickoff.vtt"
EXPECTED_ORDER = ["normalize", "extract", "contradiction-find", "catalog-maintain",
                  "decision-track", "sync-decision-index", "gap-analyse"]


def seeded_repo(tmp_path) -> EngagementRepo:
    repo = EngagementRepo(tmp_path)
    repo.write_catalog(RequirementsCatalog(frontmatter=CatalogFrontmatter(
        template_version="0.2", template_type="requirements-catalog",
        engagement=EngagementMeta(client="M", project="P", start_date=date(2026, 5, 1)),
        phase="use_case")), writer="seed")
    return repo


@pytest.fixture
def mock_runtime():
    r = MagicMock()
    r.get_agent_config = MagicMock(return_value={"model": "gpt-5.4-test"})
    # empty-ish JSON every agent tolerates -> chain runs, low counts
    r.call_model = AsyncMock(return_value={"content": "{}"})
    return r


@pytest.mark.asyncio
async def test_full_chain_runs_in_order(mock_runtime, tmp_path):
    repo = seeded_repo(tmp_path)
    wf = DiscoveryIntakeWorkflow(mock_runtime)
    summary = await wf.run(raw=VTT, kind="transcript", repo=repo,
                           engagement_id="ENG", artifact_ref=URL, today=date(2026, 5, 30))
    assert [s.name for s in summary.stages] == EXPECTED_ORDER
    assert summary.ok
    assert all(s.status == "ok" for s in summary.stages)
    assert summary.artifact_kind == "transcript" and summary.artifact_ref == URL


@pytest.mark.asyncio
async def test_extract_with_items_flows_through(mock_runtime, tmp_path):
    repo = seeded_repo(tmp_path)

    def by_agent(messages, **kwargs):
        sysmsg = messages[0]["content"]
        if "Discovery Extraction agent" in sysmsg:
            return {"content": json.dumps({"stated_requirements": [{
                "id": "REQ-1", "text": "Board pack by region monthly",
                "citation": {"type": "transcript", "sharepoint_url": URL,
                             "timestamp": "00:00:01.000",
                             "quote": "We need the board pack by region, monthly."}}]})}
        if "Catalog Maintainer" in sysmsg:
            return {"content": json.dumps({"requirements": [{
                "classification": "new", "story": "Board pack by region monthly",
                "use_case_title": "Board reporting",
                "citation": {"type": "transcript", "sharepoint_url": URL,
                             "timestamp": "00:00:01.000",
                             "quote": "We need the board pack by region, monthly."}}]})}
        return {"content": "{}"}

    mock_runtime.call_model = AsyncMock(side_effect=by_agent)
    wf = DiscoveryIntakeWorkflow(mock_runtime)
    summary = await wf.run(raw=VTT, kind="transcript", repo=repo,
                           engagement_id="ENG", artifact_ref=URL, today=date(2026, 5, 30))
    assert summary.ok
    assert summary.extracted == 1
    assert summary.requirements_added == 1
    # the requirement was actually persisted
    assert any(s.story == "Board pack by region monthly"
               for s in repo.read_catalog().user_stories)


@pytest.mark.asyncio
async def test_stage_failure_stops_and_reports(mock_runtime, tmp_path):
    repo = seeded_repo(tmp_path)
    wf = DiscoveryIntakeWorkflow(mock_runtime)
    # a malformed .vtt makes normalize raise -> run stops at stage 1
    summary = await wf.run(raw="not a vtt file", kind="transcript", repo=repo,
                           engagement_id="ENG", artifact_ref=URL, today=date(2026, 5, 30))
    assert not summary.ok
    assert summary.error and "normalize" in summary.error
    assert summary.stages[0].name == "normalize" and summary.stages[0].status == "failed"
    assert len(summary.stages) == 1   # stopped


@pytest.mark.asyncio
async def test_missing_catalog_fails_cleanly(mock_runtime, tmp_path):
    repo = EngagementRepo(tmp_path)  # no catalog seeded
    wf = DiscoveryIntakeWorkflow(mock_runtime)
    summary = await wf.run(raw=VTT, kind="transcript", repo=repo,
                           engagement_id="ENG", artifact_ref=URL, today=date(2026, 5, 30))
    assert not summary.ok
    # normalize + extract succeed; contradiction-find needs the catalog -> fails
    assert summary.error and "contradiction-find" in summary.error
