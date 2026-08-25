"""Tests for the discovery Foundry coordinator (#55687).

The Foundry lifecycle (register/dispatch) uses lazy Azure imports and is a
deploy-time concern; here we test the parts that matter for correctness: tool
definitions, the model-swap layer, multi-tenant repo resolution, and the tool
bodies (dispatched via handle_tool_call) against a mock runtime + local repos.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.discovery.foundry import (
    DiscoveryFoundryConfig,
    DiscoveryFoundryCoordinator,
    DiscoveryModelPolicy,
    build_tool_defs,
)
from data_platform_agents.discovery.repo import EngagementRepo
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    DecisionApprover,
    DecisionRecord,
    EngagementMeta,
    Owner,
    RequirementsCatalog,
    UseCase,
    UserStory,
)

VTT = "WEBVTT\n\n00:00:01.000 --> 00:00:05.000\n<v Alex>Board pack by region monthly.\n"


def make_engagement(root, eng="ENG-1", phase="use_case", **kw) -> EngagementRepo:
    p = Path(root) / eng
    p.mkdir(parents=True, exist_ok=True)
    repo = EngagementRepo(p)
    base = dict(frontmatter=CatalogFrontmatter(
        template_version="0.2", template_type="requirements-catalog",
        engagement=EngagementMeta(client="M", project="P", start_date=date(2026, 5, 1)),
        phase=phase))
    base.update(kw)
    repo.write_catalog(RequirementsCatalog(**base), writer="seed")
    return repo


@pytest.fixture
def runtime():
    r = MagicMock()
    r.get_agent_config = MagicMock(return_value={"model": "gpt-test"})
    r.call_model = AsyncMock(return_value={"content": "{}"})
    return r


def make_coord(tmp_path, runtime, *, fetcher=None):
    cfg = DiscoveryFoundryConfig(project_endpoint="https://x", model_deployment="gpt-4o",
                                 engagements_root=str(tmp_path))
    return DiscoveryFoundryCoordinator(cfg, runtime=runtime, artifact_fetcher=fetcher)


# ----- tool definitions ---------------------------------------------------


def test_tool_defs_shape():
    defs = build_tool_defs()
    names = {d["function"]["name"] for d in defs}
    assert names == {"run_discovery_intake", "close_phase", "capture_approval", "chat_about_catalog"}
    # every tool requires engagement_id (multi-tenancy)
    for d in defs:
        assert "engagement_id" in d["function"]["parameters"]["required"]


# ----- model-swap layer ---------------------------------------------------


def test_model_policy_resolution_order(monkeypatch):
    monkeypatch.delenv("DISCOVERY_MODEL_DEFAULT", raising=False)
    monkeypatch.delenv("DISCOVERY_MODEL_EXTRACTOR", raising=False)
    p = DiscoveryModelPolicy(default_model="gpt-4o")
    assert p.resolve("discoveryextractor") == "gpt-4o"          # default
    monkeypatch.setenv("DISCOVERY_MODEL_DEFAULT", "gpt-5.1")
    assert p.resolve("discoveryextractor") == "gpt-5.1"         # engagement default
    monkeypatch.setenv("DISCOVERY_MODEL_EXTRACTOR", "claude-foundry-x")
    assert p.resolve("discoveryextractor") == "claude-foundry-x"  # per-agent override
    # explicit constructor override wins outright
    p2 = DiscoveryModelPolicy(overrides={"discoveryextractor": "pinned"})
    assert p2.resolve("discoveryextractor") == "pinned"


def test_model_policy_install_rebinds_get_agent_config():
    rt = MagicMock()
    DiscoveryModelPolicy(default_model="gpt-9").install(rt)
    assert rt.get_agent_config("discoverymaintainer") == {"model": "gpt-9"}


# ----- multi-tenancy ------------------------------------------------------


def test_repo_for_rejects_traversal(tmp_path, runtime):
    coord = make_coord(tmp_path, runtime)
    with pytest.raises(ValueError, match="invalid engagement_id"):
        coord.repo_for("../escape")


# ----- dispatch routing ---------------------------------------------------


@pytest.mark.asyncio
async def test_unknown_tool(tmp_path, runtime):
    coord = make_coord(tmp_path, runtime)
    out = await coord.handle_tool_call("frobnicate", {})
    assert "unknown tool" in out["error"]


@pytest.mark.asyncio
async def test_run_discovery_intake_needs_fetcher(tmp_path, runtime):
    make_engagement(tmp_path)
    coord = make_coord(tmp_path, runtime)  # no fetcher
    out = await coord.handle_tool_call("run_discovery_intake",
        {"engagement_id": "ENG-1", "artifact_url": "https://sp/x.vtt", "kind": "transcript"})
    assert "artifact_fetcher" in out["error"]


@pytest.mark.asyncio
async def test_run_discovery_intake_runs(tmp_path, runtime):
    make_engagement(tmp_path)
    coord = make_coord(tmp_path, runtime, fetcher=lambda url: (VTT, "transcript"))
    out = await coord.handle_tool_call("run_discovery_intake",
        {"engagement_id": "ENG-1", "artifact_url": "https://sp/x.vtt", "kind": "transcript"})
    assert "stages" in out and out["artifact_kind"] == "transcript"
    assert [s["name"] for s in out["stages"]][0] == "normalize"


# ----- close_phase (deterministic) ----------------------------------------


@pytest.mark.asyncio
async def test_close_phase_advances(tmp_path, runtime):
    repo = make_engagement(tmp_path, phase="use_case",
        use_cases=[UseCase(id="UC-001", title="B", audience="a",
                           sponsor=Owner(name="TBD", role="sponsor"), success_criteria="c")])
    coord = make_coord(tmp_path, runtime)
    out = await coord.handle_tool_call("close_phase", {"engagement_id": "ENG-1", "phase": "use_case"})
    assert out["closed"] == "use_case" and out["now"] == "data_custodians"
    assert repo.read_catalog().frontmatter.phase == "data_custodians"


@pytest.mark.asyncio
async def test_close_wrong_phase_errors(tmp_path, runtime):
    make_engagement(tmp_path, phase="use_case")
    coord = make_coord(tmp_path, runtime)
    out = await coord.handle_tool_call("close_phase", {"engagement_id": "ENG-1", "phase": "sources_quality"})
    assert "can only close the current phase" in out["error"]


# ----- chat_about_catalog -------------------------------------------------


@pytest.mark.asyncio
async def test_chat_about_catalog_grounds_and_answers(tmp_path, runtime):
    make_engagement(tmp_path, phase="use_case",
        user_stories=[UserStory(id="US-001", story="Board pack by region", use_case="UC-001",
                                owner=Owner(name="Alex", role="Head"))],
        use_cases=[UseCase(id="UC-001", title="Board reporting", audience="Board",
                           sponsor=Owner(name="Alex", role="Head"), success_criteria="c")])
    runtime.call_model = AsyncMock(return_value={"content": "US-001 covers the board pack by region."})
    coord = make_coord(tmp_path, runtime)
    out = await coord.handle_tool_call("chat_about_catalog",
        {"engagement_id": "ENG-1", "question": "What do we have on the board pack?"})
    assert "US-001" in out["answer"]
    # the model was grounded on the catalog (US-001 appears in the prompt)
    sent = runtime.call_model.call_args.kwargs["messages"][1]["content"]
    assert "US-001" in sent and "Board pack by region" in sent
