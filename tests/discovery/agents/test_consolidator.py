import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.discovery.agents import CatalogConsolidator
from discovery.test_final_consolidation import _catalog


@pytest.mark.asyncio
async def test_model_only_proposes_and_guard_applies():
    runtime = MagicMock()
    runtime.get_agent_config.return_value = {"model": "claude-opus-4-7"}
    runtime.call_model = AsyncMock(return_value={"content": json.dumps({
        "use_case_groups": [{"canonical_id": "UC-001", "member_ids": ["UC-002"],
                             "rationale": "same capability"}],
        "story_groups": [{"canonical_id": "US-001", "member_ids": ["US-002"],
                          "rationale": "same outcome"}],
    })})
    updated, report = await CatalogConsolidator(runtime).consolidate(_catalog())
    assert updated.use_cases[1].superseded_by == "UC-001"
    assert updated.user_stories[1].superseded_by == "US-001"
    assert report.wrote_anything


@pytest.mark.asyncio
async def test_unparseable_plan_fails_loudly():
    runtime = MagicMock()
    runtime.get_agent_config.return_value = {}
    runtime.call_model = AsyncMock(return_value={"content": "not json"})
    with pytest.raises(ValueError, match="no parseable JSON"):
        await CatalogConsolidator(runtime).consolidate(_catalog())


def test_prompt_distinguishes_use_case_rollup_from_story_deduplication():
    prompt = CatalogConsolidator(MagicMock()).system_prompt
    assert "For USE CASES" in prompt
    assert "supporting sub-capabilities" in prompt
    assert "For STORIES" in prompt
    assert "SAME user outcome" in prompt
