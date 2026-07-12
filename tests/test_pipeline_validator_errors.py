"""Tests for PipelineValidator error-surfacing (ADO #55657).

Before this fix, an LLM response with overall_status='fail' produced an
AgentResult with status=FAILED but error=None. The DebugEngineer then
read 'Fix validation errors in YAML config: [None]' and couldn't act on
a real diagnostic.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from data_platform_agents.build.agents.pipeline_validator import PipelineValidator
from data_platform_agents.core.base_agent import AgentContext, AgentStatus


@pytest.fixture
def validator(mock_runtime):
    return PipelineValidator(mock_runtime)


def _call_model_returning(content: str):
    """Patch _call_model on the validator to return a single tool-call-free response."""
    return AsyncMock(return_value={"content": content, "tool_calls": None, "usage": {"total_tokens": 0}})


class TestSummariseHelper:
    """Direct tests on _summarize_validation_errors — independent of the
    surrounding LLM machinery."""

    def test_blocking_issues_take_priority(self):
        out = {
            "overall_status": "fail",
            "stages": {"yaml_syntax": {"status": "fail", "errors": ["yaml broke"]}},
            "summary": {"total_errors": 3, "blocking_issues": ["Source table missing", "FK unresolved"]},
        }
        msg = PipelineValidator._summarize_validation_errors(out)
        assert "Source table missing" in msg
        assert "FK unresolved" in msg

    def test_falls_back_to_per_stage_errors(self):
        out = {
            "overall_status": "fail",
            "stages": {
                "yaml_syntax": {"status": "fail", "errors": ["unclosed quote on line 12"]},
                "schema_validation": {"status": "fail", "errors": ["src.contact column missing"]},
            },
            "summary": {"total_errors": 2, "blocking_issues": []},
        }
        msg = PipelineValidator._summarize_validation_errors(out)
        assert "[yaml_syntax]" in msg and "unclosed quote" in msg
        assert "[schema_validation]" in msg and "src.contact" in msg

    def test_includes_invalid_expressions(self):
        out = {
            "overall_status": "fail",
            "stages": {
                "expression_validation": {
                    "status": "fail",
                    "errors": [],
                    "invalid_expressions": ["hash(TargetAlias)"],
                },
            },
            "summary": {},
        }
        msg = PipelineValidator._summarize_validation_errors(out)
        assert "invalid expression: hash(TargetAlias)" in msg

    def test_count_only_fallback(self):
        out = {
            "overall_status": "fail",
            "stages": {},
            "summary": {"total_errors": 5, "blocking_issues": []},
        }
        msg = PipelineValidator._summarize_validation_errors(out)
        assert "5 error" in msg

    def test_no_details_at_all(self):
        out = {"overall_status": "fail"}
        msg = PipelineValidator._summarize_validation_errors(out)
        assert "no error details" in msg


class TestExecuteErrorPropagation:
    """Drive the validator's execute() and assert AgentResult.error is set."""

    @pytest.mark.asyncio
    async def test_fail_with_blocking_issues_populates_error(self, validator):
        body = (
            '{"overall_status":"fail",'
            '"stages":{"schema_validation":{"status":"fail","errors":["src.contact missing"]}},'
            '"summary":{"total_errors":1,"blocking_issues":["Source schema missing src.contact"]}}'
        )
        with patch.object(validator, "_call_model", _call_model_returning(body)):
            ctx = AgentContext(workflow_id="v")
            result = await validator.execute("validate", ctx)

        assert result.status == AgentStatus.FAILED
        assert result.error is not None
        assert "Source schema missing src.contact" in result.error
        # Output is still the parsed dict, no truncation
        assert result.output.get("overall_status") == "fail"

    @pytest.mark.asyncio
    async def test_pass_does_not_set_error(self, validator):
        body = '{"overall_status":"pass","stages":{},"summary":{"total_errors":0}}'
        with patch.object(validator, "_call_model", _call_model_returning(body)):
            result = await validator.execute("validate", AgentContext(workflow_id="v"))
        assert result.status == AgentStatus.COMPLETED
        assert result.error is None

    @pytest.mark.asyncio
    async def test_fail_with_only_stage_errors(self, validator):
        body = (
            '{"overall_status":"fail",'
            '"stages":{"expression_validation":{"status":"fail","errors":["unclosed paren"]}},'
            '"summary":{"total_errors":1}}'
        )
        with patch.object(validator, "_call_model", _call_model_returning(body)):
            result = await validator.execute("validate", AgentContext(workflow_id="v"))
        assert result.status == AgentStatus.FAILED
        assert "[expression_validation]" in result.error
        assert "unclosed paren" in result.error
