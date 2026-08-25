"""Tests for the build-side capability gate (D7 / B3, #58378).

``check_yaml_capabilities`` is the deterministic gate the PipelineValidator runs
BEFORE its LLM loop, so a generated YAML that names an unregistered plugin is
rejected before Loop A burns a debug/regeneration attempt on a config the engine
would silently no-op.

These are the exact Kingsway shapes: the ``dedupe_latest`` no-op (D7), an
``scd_history`` stage plugin that should have been a write policy (B3), and the
``delta_load`` trap this repo's own knowledge file documents.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from data_platform_agents.build.agents.pipeline_validator import PipelineValidator
from data_platform_agents.build.tools.capability_check import (
    assert_yaml_capabilities,
    check_yaml_capabilities,
)
from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.core.capabilities import CapabilityMismatchError

_DEDUPE_LATEST_YAML = """
name: product
layer: silver
stages:
  - name: dedupe
    extensions:
      stage_plugin: dedupe_latest
      order_by: updated_at
"""

_REGISTERED_YAML = """
name: product
layer: silver
stages:
  - name: dedupe
    extensions:
      stage_plugin: dedupe_keep_last
      order_by: updated_at
policies:
  optimisation:
    load_mode: merge
    merge_strategy: scd_type2
"""


class TestCheckYamlCapabilities:
    def test_dedupe_latest_is_flagged(self):
        """The D7 no-op is caught deterministically, with the substitute named."""
        problems = check_yaml_capabilities(_DEDUPE_LATEST_YAML)
        assert len(problems) == 1
        assert problems[0].construct == "dedupe_latest"
        assert problems[0].use_instead == "dedupe_keep_last"

    def test_registered_config_is_clean(self):
        """A config using only registered plugins + accepted policies passes."""
        assert check_yaml_capabilities(_REGISTERED_YAML) == []

    def test_scd_history_stage_plugin_is_flagged(self):
        """B3: SCD2 must be a write policy — an scd_history *stage plugin* is a no-op."""
        yaml_config = """
name: product
stages:
  - name: history
    extensions:
      stage_plugin: scd_history
"""
        problems = check_yaml_capabilities(yaml_config)
        assert [p.construct for p in problems] == ["scd_history"]

    def test_delta_load_trap_is_flagged(self):
        """The repo's own knowledge file documents delta_load — it is unregistered."""
        yaml_config = """
name: customer
stages:
  - name: load
    extensions:
      stage_plugin: delta_load
"""
        problems = check_yaml_capabilities(yaml_config)
        assert problems and problems[0].construct == "delta_load"

    def test_unregistered_column_transform_is_flagged(self):
        yaml_config = """
name: customer
stages:
  - name: base
    columns:
      - name: email
        extensions:
          transform: scramble_pii
"""
        problems = check_yaml_capabilities(yaml_config)
        assert problems and problems[0].category == "column_plugin"
        assert problems[0].construct == "scramble_pii"

    def test_registered_column_transform_is_clean(self):
        yaml_config = """
name: customer
stages:
  - name: base
    columns:
      - name: email
        extensions:
          transform: mask_email
"""
        assert check_yaml_capabilities(yaml_config) == []

    def test_unsupported_load_mode_is_flagged(self):
        yaml_config = "name: x\npolicies:\n  optimisation:\n    load_mode: upsert\n"
        problems = check_yaml_capabilities(yaml_config)
        assert problems and problems[0].category == "load_mode"

    def test_defaults_placeholder_is_not_a_false_positive(self):
        """A ${defaults.*} placeholder is resolved by the engine, not a plugin name."""
        yaml_config = """
name: x
stages:
  - name: s
    extensions:
      stage_plugin: ${defaults.stage.plugin}
"""
        assert check_yaml_capabilities(yaml_config) == []

    def test_malformed_yaml_is_not_our_error_to_report(self):
        """A YAML parse error is the syntax validator's job — we stay silent."""
        assert check_yaml_capabilities("name: [unclosed") == []

    def test_collects_multiple_problems(self):
        yaml_config = """
name: x
stages:
  - name: dedupe
    extensions:
      stage_plugin: dedupe_latest
      order_by: t
policies:
  optimisation:
    load_mode: upsert
"""
        problems = check_yaml_capabilities(yaml_config)
        assert {p.construct for p in problems} == {"dedupe_latest", "upsert"}

    def test_assert_variant_raises_first(self):
        with pytest.raises(CapabilityMismatchError):
            assert_yaml_capabilities(_DEDUPE_LATEST_YAML)


class TestValidatorGate:
    """The gate is wired into PipelineValidator.execute BEFORE any LLM call."""

    @pytest.fixture
    def validator(self, mock_runtime):
        return PipelineValidator(mock_runtime)

    @pytest.mark.asyncio
    async def test_capability_mismatch_fails_without_calling_the_model(self, validator):
        """A D7 config is rejected deterministically — the LLM is never invoked.

        This is the whole point: the validator must not spend its tool loop (or a
        Loop-A debug attempt) on a config the engine would silently no-op.
        """
        validator._call_model = AsyncMock(
            side_effect=AssertionError("LLM must not be called on a capability mismatch")
        )
        ctx = AgentContext(workflow_id="w").with_artifact("yaml_config", _DEDUPE_LATEST_YAML)
        result = await validator.execute("Validate the generated YAML", ctx)
        assert result.status == AgentStatus.FAILED
        assert result.artifacts.get("capability_mismatch") is True
        assert "dedupe_latest" in result.error
        # shaped like the LLM validator's output so the DebugEngineer handoff works
        assert result.output["overall_status"] == "fail"
        assert result.output["summary"]["blocking_issues"]

    @pytest.mark.asyncio
    async def test_clean_config_passes_the_gate_and_reaches_the_model(self, validator):
        """A registered-plugin config passes the gate; the LLM validator then runs."""
        validator._call_model = AsyncMock(
            return_value={"content": '{"overall_status": "pass"}',
                          "tool_calls": None, "usage": {"total_tokens": 0}}
        )
        ctx = AgentContext(workflow_id="w").with_artifact("yaml_config", _REGISTERED_YAML)
        result = await validator.execute("Validate the generated YAML", ctx)
        assert result.status == AgentStatus.COMPLETED
        validator._call_model.assert_awaited()
