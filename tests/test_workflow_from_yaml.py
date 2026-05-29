"""Tests for EndToEndTableWorkflow's --from-yaml + --skip-pr paths.

Scope (ADO #56364): from_yaml seeds yaml_config and skips MappingParser +
ConfigGenerator + PipelineValidator + lint; skip_pr causes the open_pr step
to be skipped at the end. These tests exercise the workflow logic without
invoking Fabric or the LLM by patching the deterministic helpers and the
agent runtime.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from data_platform_agents.workflows.base import WorkflowStatus
from data_platform_agents.workflows.end_to_end_table import EndToEndTableWorkflow


@pytest.fixture
def workflow(mock_runtime):
    return EndToEndTableWorkflow(mock_runtime)


@pytest.mark.asyncio
async def test_from_yaml_missing_file_fails_without_invoking_agents(
    workflow, tmp_path: Path
):
    """A bad from_yaml path returns failed result before any agent runs."""
    missing = tmp_path / "does_not_exist.yaml"
    result = await workflow.execute(
        request="test",
        ticket_id="0",
        repo_path=str(tmp_path),
        table_name="x",
        layer="silver",
        from_yaml=str(missing),
        skip_pr=True,
    )
    assert result.status == WorkflowStatus.FAILED
    assert result.error is not None and "from_yaml file not found" in result.error
    # No agent steps recorded — we bailed before parse_mapping.
    assert result.steps == []


@pytest.mark.asyncio
async def test_from_yaml_skips_mapping_parser_and_config_generator(
    workflow, tmp_path: Path, sample_yaml_config: str
):
    """When from_yaml is provided, parse_mapping + generate_yaml_attempt_* +
    validate_schema_attempt_* + lint_expressions_attempt_* must not appear."""
    yaml_path = tmp_path / "from.yaml"
    yaml_path.write_text(sample_yaml_config)

    # Make the deterministic post-YAML steps fail fast so the workflow exits
    # cleanly after we've passed the from_yaml/skip-parse branch and we don't
    # need to mock the full Fabric stack.
    with patch.object(
        workflow,
        "_resolve_dependencies",
        AsyncMock(return_value=(False, "stop_here_for_test")),
    ):
        result = await workflow.execute(
            request="test",
            ticket_id="0",
            repo_path=str(tmp_path),
            table_name="d_contact",
            layer="gold",
            from_yaml=str(yaml_path),
            skip_pr=True,
        )

    step_names = [s.name for s in result.steps]
    # LLM-driven YAML pipeline must not appear.
    assert "parse_mapping" not in step_names
    assert not any(n.startswith("generate_yaml_attempt_") for n in step_names)
    assert not any(n.startswith("validate_schema_attempt_") for n in step_names)
    assert not any(n.startswith("lint_expressions_attempt_") for n in step_names)
    # And we got far enough to reach the dependency gate.
    assert "resolve_dependencies" in step_names


def _run_step_seeds_pass(workflow):
    """Build an AsyncMock for _run_step that also seeds context.artifacts with
    a passing observation_report so the workflow's post-observer pass-check
    succeeds. Returns the mock for further introspection."""
    async def _impl(result, context, agent, step_name, task):
        if step_name.startswith("observe_"):
            context.artifacts["observation_report"] = {"verdict": "pass"}
        return True
    return AsyncMock(side_effect=_impl)


@pytest.mark.asyncio
async def test_skip_pr_records_open_pr_skipped_instead_of_open_pr(
    workflow, tmp_path: Path, sample_yaml_config: str
):
    """skip_pr=True must replace the open_pr step with open_pr_skipped."""
    yaml_path = tmp_path / "from.yaml"
    yaml_path.write_text(sample_yaml_config)

    with (
        patch.object(workflow, "_resolve_dependencies", AsyncMock(return_value=(True, "ok"))),
        patch.object(workflow, "_route_yaml_for_upload", return_value=(True, "ok")),
        patch.object(workflow, "_assert_table_built", AsyncMock(return_value=(True, "ok"))),
        patch.object(workflow, "_run_step", _run_step_seeds_pass(workflow)),
    ):
        result = await workflow.execute(
            request="test",
            ticket_id="0",
            repo_path=str(tmp_path),
            table_name="d_contact",
            layer="gold",
            from_yaml=str(yaml_path),
            skip_pr=True,
        )

    step_names = [s.name for s in result.steps]
    assert "open_pr_skipped" in step_names
    assert "open_pr" not in step_names


@pytest.mark.asyncio
async def test_without_skip_pr_invokes_open_pr_agent(
    workflow, tmp_path: Path, sample_yaml_config: str
):
    """skip_pr=False (default) routes through ADOIntegrator with step name open_pr."""
    yaml_path = tmp_path / "from.yaml"
    yaml_path.write_text(sample_yaml_config)

    run_step_mock = _run_step_seeds_pass(workflow)
    with (
        patch.object(workflow, "_resolve_dependencies", AsyncMock(return_value=(True, "ok"))),
        patch.object(workflow, "_route_yaml_for_upload", return_value=(True, "ok")),
        patch.object(workflow, "_assert_table_built", AsyncMock(return_value=(True, "ok"))),
        patch.object(workflow, "_run_step", run_step_mock),
    ):
        result = await workflow.execute(
            request="test",
            ticket_id="0",
            repo_path=str(tmp_path),
            table_name="d_contact",
            layer="gold",
            from_yaml=str(yaml_path),
            skip_pr=False,
        )

    step_names = [s.name for s in result.steps]
    assert "open_pr_skipped" not in step_names
    # _run_step was invoked with step_name="open_pr" by the workflow.
    invoked_step_names = [c.kwargs.get("step_name") or c.args[3]
                          for c in run_step_mock.call_args_list]
    assert "open_pr" in invoked_step_names
