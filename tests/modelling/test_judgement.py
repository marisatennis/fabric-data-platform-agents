"""Tests for the modelling judgement overlay (LLM prose refinement).

The load-bearing property is *structural invariance*: narration may rewrite a
finding's prose but never its id / source / severity. These tests pin that down
both at the pure-helper level and through the SourceProfiler agent method.
"""

from __future__ import annotations

import json

import pytest

from data_platform_agents.core.base_agent import AgentContext
from data_platform_agents.discovery.schemas import DataQualityFinding, Owner
from data_platform_agents.modelling.agents.source_profiler import SourceProfiler
from data_platform_agents.modelling.judgement import (
    apply_narration,
    parse_narration,
    render_narration_prompt,
)
from data_platform_agents.modelling.profiling import SourceProfileReport
from data_platform_agents.modelling.profiling.profiler import TableProfile


@pytest.fixture
def _owner() -> Owner:
    return Owner(name="Dana Okoro", role="Data Owner", email="dana@example.com")


@pytest.fixture
def _findings(_owner: Owner) -> list[DataQualityFinding]:
    return [
        DataQualityFinding(id="DQ-001", source_id="S-001", issue="null customer_id 12%",
                           severity="high", owner=_owner, remediation="backfill"),
        DataQualityFinding(id="DQ-002", source_id="S-001", issue="dup rows",
                           severity="medium", owner=_owner, remediation="dedupe"),
    ]


@pytest.fixture
def _report() -> SourceProfileReport:
    return SourceProfileReport(
        system_name="POS",
        tables=[TableProfile(table="orders", row_count=1000, sampled=False, columns=[])],
    )


class TestRenderPrompt:
    def test_prompt_carries_ids_severity_and_source(self, _report, _findings):
        prompt = render_narration_prompt(_report, _findings)
        assert "DQ-001" in prompt and "DQ-002" in prompt
        assert "[high]" in prompt and "source=S-001" in prompt
        assert "POS" in prompt


class TestParseNarration:
    def test_valid_object(self):
        raw = json.dumps({"DQ-001": {"issue": "12% of orders lack a customer id",
                                     "remediation": "Backfill from the CRM export"}})
        assert parse_narration(raw) == {
            "DQ-001": {"issue": "12% of orders lack a customer id",
                       "remediation": "Backfill from the CRM export"}
        }

    def test_prose_wrapped_in_chatter_is_extracted(self):
        raw = 'Sure!\n{"DQ-001": {"issue": "x"}}\nHope that helps.'
        assert parse_narration(raw) == {"DQ-001": {"issue": "x"}}

    def test_garbage_returns_empty(self):
        assert parse_narration("no json here") == {}
        assert parse_narration("") == {}
        assert parse_narration("{not valid json}") == {}

    def test_non_prose_keys_are_dropped(self):
        raw = json.dumps({"DQ-001": {"severity": "low", "source_id": "S-999",
                                     "issue": "kept"}})
        assert parse_narration(raw) == {"DQ-001": {"issue": "kept"}}

    def test_empty_and_nonstring_values_dropped(self):
        raw = json.dumps({"DQ-001": {"issue": "   ", "remediation": 5}})
        assert parse_narration(raw) == {}


class TestApplyNarration:
    def test_prose_is_updated(self, _findings):
        out = apply_narration(_findings, {"DQ-001": {"issue": "clearer", "remediation": "fix"}})
        assert out[0].issue == "clearer"
        assert out[0].remediation == "fix"

    def test_structural_fields_never_change(self, _findings):
        # Even if the model tries to smuggle structure in, only prose is applied.
        out = apply_narration(_findings, {"DQ-001": {"issue": "clearer"}})
        for before, after in zip(_findings, out):
            assert (after.id, after.source_id, after.severity) == (
                before.id, before.source_id, before.severity
            )

    def test_missing_field_keeps_original(self, _findings):
        out = apply_narration(_findings, {"DQ-001": {"issue": "only issue changed"}})
        assert out[0].remediation == "backfill"  # unchanged

    def test_unrefined_findings_pass_through(self, _findings):
        out = apply_narration(_findings, {"DQ-001": {"issue": "x"}})
        assert out[1] == _findings[1]  # DQ-002 untouched

    def test_empty_refined_is_identity(self, _findings):
        assert apply_narration(_findings, {}) == _findings


@pytest.mark.asyncio
class TestNarrateFindingsAgent:
    @pytest.fixture
    def agent(self, mock_runtime) -> SourceProfiler:
        return SourceProfiler(mock_runtime)

    async def test_refines_prose_from_model(self, agent, mock_runtime, _report, _findings):
        mock_runtime.call_model.return_value = {
            "content": json.dumps({"DQ-001": {"issue": "12% of orders have no customer"}}),
        }
        out = await agent.narrate_findings(_report, _findings)
        assert out[0].issue == "12% of orders have no customer"
        # structure preserved across the whole list
        for before, after in zip(_findings, out):
            assert (after.id, after.source_id, after.severity) == (
                before.id, before.source_id, before.severity
            )

    async def test_degrades_when_model_raises(self, agent, mock_runtime, _report, _findings):
        mock_runtime.call_model.side_effect = RuntimeError("backend down")
        out = await agent.narrate_findings(_report, _findings)
        assert out == _findings  # deterministic findings survive

    async def test_empty_findings_short_circuits(self, agent, mock_runtime, _report):
        out = await agent.narrate_findings(_report, [])
        assert out == []
        mock_runtime.call_model.assert_not_called()


@pytest.mark.asyncio
class TestExecuteOptIn:
    """Narration is opt-in via metadata — default runs stay deterministic."""

    async def test_execute_does_not_narrate_by_default(
        self, mock_runtime, catalog, crm_source
    ):
        agent = SourceProfiler(mock_runtime)
        ctx = AgentContext(
            workflow_id="wf",
            artifacts={"catalog": catalog, "source_id": "S-001", "connector": crm_source},
        )
        await agent.execute("Profile S-001", ctx)
        mock_runtime.call_model.assert_not_called()
