"""Integration contract for the opt-in Microsoft Agent Framework slice."""

from unittest.mock import AsyncMock, patch

import pytest

from data_platform_agents.build.workflows.end_to_end_table import EndToEndTableWorkflow
from data_platform_agents.core.agent_framework_workflow import (
    AgentFrameworkState,
    AgentFrameworkStepError,
)


@pytest.mark.asyncio
async def test_opt_in_slice_replaces_only_classic_mapping_steps(mock_runtime, tmp_path):
    workflow = EndToEndTableWorkflow(mock_runtime)

    async def framework_run(
        runtime, context, checkpoint_storage=None, checkpoint_id=None
    ):
        context.artifacts.update(
            {
                "mapping_spec": {"name": "d_store"},
                "yaml_config": "name: d_store\nlayer: gold\n",
                "validation_results": {"valid": True},
            }
        )
        return AgentFrameworkState(
            context=context,
            completed_steps=["parse_mapping", "generate_yaml", "validate_schema"],
        )

    with (
        patch(
            "data_platform_agents.core.agent_framework_workflow.run_mapping_validation_workflow",
            side_effect=framework_run,
        ),
        patch.object(workflow, "_lint_expressions", AsyncMock(return_value=[])),
        patch.object(
            workflow,
            "_validate_approved_semantics",
            return_value=(True, "approved"),
        ),
        patch.object(
            workflow,
            "_resolve_dependencies",
            AsyncMock(return_value=(False, "stop_after_mapping")),
        ),
    ):
        result = await workflow.execute(
            request="test",
            ticket_id="58254",
            repo_path=str(tmp_path),
            table_name="d_store",
            layer="gold",
            agent_framework_mapping_slice=True,
            no_external_writes=True,
        )

    step_names = [step.name for step in result.steps]
    assert "agent_framework_mapping_attempt_1" in step_names
    assert "agent_framework_lint_attempt_1" in step_names
    assert "parse_mapping" not in step_names
    assert not any(name.startswith("generate_yaml_attempt_") for name in step_names)
    assert result.artifacts["yaml_config"].startswith("name: d_store")
    assert "resolve_dependencies" in step_names


@pytest.mark.asyncio
async def test_opt_in_slice_uses_existing_bounded_debug_retry(mock_runtime, tmp_path):
    workflow = EndToEndTableWorkflow(mock_runtime)
    attempts = 0

    async def framework_run(
        runtime, context, checkpoint_storage=None, checkpoint_id=None
    ):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise AgentFrameworkStepError("generate_yaml failed: planted")
        context.artifacts["yaml_config"] = "name: d_store\nlayer: gold\n"
        return AgentFrameworkState(
            context=context,
            completed_steps=["parse_mapping", "generate_yaml", "validate_schema"],
        )

    async def run_step(result, context, agent, step_name, task):
        return step_name.startswith("debug_agent_framework_mapping_attempt_")

    with (
        patch(
            "data_platform_agents.core.agent_framework_workflow.run_mapping_validation_workflow",
            side_effect=framework_run,
        ),
        patch.object(workflow, "_run_step", side_effect=run_step),
        patch.object(workflow, "_lint_expressions", AsyncMock(return_value=[])),
        patch.object(
            workflow,
            "_validate_approved_semantics",
            return_value=(True, "approved"),
        ),
        patch.object(
            workflow,
            "_resolve_dependencies",
            AsyncMock(return_value=(False, "stop_after_mapping")),
        ),
    ):
        result = await workflow.execute(
            request="test",
            ticket_id="58254",
            repo_path=str(tmp_path),
            table_name="d_store",
            layer="gold",
            agent_framework_mapping_slice=True,
            no_external_writes=True,
        )

    assert attempts == 2
    assert [step.name for step in result.steps][:3] == [
        "agent_framework_mapping_attempt_1",
        "agent_framework_mapping_attempt_2",
        "agent_framework_lint_attempt_2",
    ]


@pytest.mark.asyncio
async def test_resumed_state_is_reattached_before_semantic_gate(mock_runtime, tmp_path):
    workflow = EndToEndTableWorkflow(mock_runtime)
    approved = AsyncMock(return_value=(True, "approved"))

    async def resumed_run(runtime, context, checkpoint_storage=None, checkpoint_id=None):
        restored_context = type(context)(
            workflow_id="restored",
            ticket_id=context.ticket_id,
            artifacts={
                **context.artifacts,
                "mapping_spec": {"name": "d_store"},
                "yaml_config": "name: d_store\nlayer: gold\n",
                "validation_results": {"valid": True},
            },
            metadata=context.metadata,
        )
        return AgentFrameworkState(
            context=restored_context,
            completed_steps=["parse_mapping", "generate_yaml", "validate_schema"],
        )

    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint_dir.mkdir()
    with (
        patch(
            "data_platform_agents.core.agent_framework_workflow.run_mapping_validation_workflow",
            side_effect=resumed_run,
        ),
        patch.object(workflow, "_lint_expressions", AsyncMock(return_value=[])),
        patch.object(workflow, "_validate_approved_semantics", approved),
        patch.object(
            workflow,
            "_resolve_dependencies",
            AsyncMock(return_value=(False, "stop_after_mapping")),
        ),
    ):
        await workflow.execute(
            request="test",
            ticket_id="58254",
            repo_path=str(tmp_path),
            table_name="d_store",
            layer="gold",
            agent_framework_mapping_slice=True,
            agent_framework_checkpoint_dir=str(checkpoint_dir),
            agent_framework_resume_checkpoint="checkpoint-1",
            no_external_writes=True,
        )

    gate_context = approved.call_args.args[0]
    assert gate_context.artifacts["yaml_config"].startswith("name: d_store")
