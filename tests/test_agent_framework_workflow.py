"""Vertical-slice tests for the Microsoft Agent Framework migration seam."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from agent_framework import FileCheckpointStorage

from data_platform_agents.core.agent_framework_workflow import (
    AgentFrameworkState,
    AgentFrameworkStepError,
    build_mapping_validation_workflow,
    compare_mapping_validation_paths,
    run_mapping_validation_workflow,
    score_yaml_contract,
)
from data_platform_agents.core.base_agent import (
    AgentContext,
    AgentResult,
    AgentStatus,
)


def _agent(
    name: str,
    status: AgentStatus = AgentStatus.COMPLETED,
    artifacts: dict | None = None,
):
    agent = MagicMock()
    agent.execute = AsyncMock(
        return_value=AgentResult(
            agent_name=name,
            status=status,
            output={"stage": name},
            error=None if status == AgentStatus.COMPLETED else "planted failure",
            artifacts=artifacts or {},
        )
    )
    return agent


def _file_storage(path):
    return FileCheckpointStorage(
        path,
        allowed_checkpoint_types=[
            "data_platform_agents.core.agent_framework_workflow:AgentFrameworkState",
            "data_platform_agents.core.base_agent:AgentContext",
            "data_platform_agents.core.base_agent:AgentResult",
            "data_platform_agents.core.base_agent:AgentStatus",
        ],
    )


@pytest.mark.asyncio
async def test_mapping_validation_slice_runs_in_order():
    parser, generator, validator = _agent("parser"), _agent("generator"), _agent("validator")
    with (
        patch("data_platform_agents.build.agents.MappingParser", return_value=parser),
        patch("data_platform_agents.build.agents.ConfigGenerator", return_value=generator),
        patch("data_platform_agents.build.agents.PipelineValidator", return_value=validator),
    ):
        workflow = build_mapping_validation_workflow(MagicMock())
        outputs = []
        async for event in workflow.run(
            AgentFrameworkState(context=AgentContext(workflow_id="wf-1")),
            stream=True,
        ):
            if event.type == "output":
                outputs.append(event.data)

    assert len(outputs) == 1
    assert outputs[0].completed_steps == [
        "parse_mapping",
        "generate_yaml",
        "validate_schema",
    ]
    assert set(outputs[0].results) == set(outputs[0].completed_steps)
    parser.execute.assert_awaited_once()
    generator.execute.assert_awaited_once()
    validator.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_mapping_validation_slice_stops_on_failed_agent():
    parser = _agent("parser")
    generator = _agent("generator", AgentStatus.FAILED)
    validator = _agent("validator")
    with (
        patch("data_platform_agents.build.agents.MappingParser", return_value=parser),
        patch("data_platform_agents.build.agents.ConfigGenerator", return_value=generator),
        patch("data_platform_agents.build.agents.PipelineValidator", return_value=validator),
    ):
        workflow = build_mapping_validation_workflow(MagicMock())
        with pytest.raises(AgentFrameworkStepError, match="generate_yaml failed"):
            async for _ in workflow.run(
                AgentFrameworkState(context=AgentContext(workflow_id="wf-2")),
                stream=True,
            ):
                pass

    validator.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_mapping_validation_slice_propagates_domain_artifacts():
    parser = _agent("parser", artifacts={"mapping_spec": {"name": "d_store"}})
    generator = _agent("generator", artifacts={"yaml_config": "name: d_store"})
    validator = _agent("validator", artifacts={"validation_results": {"valid": True}})
    with (
        patch("data_platform_agents.build.agents.MappingParser", return_value=parser),
        patch("data_platform_agents.build.agents.ConfigGenerator", return_value=generator),
        patch("data_platform_agents.build.agents.PipelineValidator", return_value=validator),
    ):
        workflow = build_mapping_validation_workflow(MagicMock())
        output = None
        async for event in workflow.run(
            AgentFrameworkState(context=AgentContext(workflow_id="wf-artifacts")),
            stream=True,
        ):
            if event.type == "output":
                output = event.data

    assert output is not None
    assert output.context.artifacts == {
        "mapping_spec": {"name": "d_store"},
        "yaml_config": "name: d_store",
        "validation_results": {"valid": True},
    }
    assert generator.execute.await_args.kwargs["context"].artifacts["mapping_spec"] == {
        "name": "d_store"
    }
    assert validator.execute.await_args.kwargs["context"].artifacts["yaml_config"] == "name: d_store"


@pytest.mark.asyncio
async def test_comparison_runs_isolated_paths_and_reports_equivalent_contracts():
    created = []

    def make_parser(_runtime):
        agent = _agent("parser", artifacts={"mapping_spec": {"name": "d_store"}})
        created.append(agent)
        return agent

    def make_generator(_runtime):
        agent = _agent("generator", artifacts={"yaml_config": "name: d_store"})
        created.append(agent)
        return agent

    def make_validator(_runtime):
        agent = _agent("validator", artifacts={"validation_results": {"valid": True}})
        created.append(agent)
        return agent

    context = AgentContext(
        workflow_id="compare",
        artifacts={"repo_path": "/engagement", "table_name": "d_store"},
    )
    with (
        patch("data_platform_agents.build.agents.MappingParser", side_effect=make_parser),
        patch("data_platform_agents.build.agents.ConfigGenerator", side_effect=make_generator),
        patch("data_platform_agents.build.agents.PipelineValidator", side_effect=make_validator),
    ):
        comparison = await compare_mapping_validation_paths(MagicMock(), context)

    assert comparison.gate_passed
    assert comparison.classic.completed_steps == comparison.agent_framework.completed_steps
    assert context.artifacts == {"repo_path": "/engagement", "table_name": "d_store"}
    assert len(created) == 6


def test_golden_contract_rejects_unapproved_executable_stages():
    golden = {
        "name": "d_store", "layer": "gold", "target_schema": "dimension",
        "load_mode": "overwrite",
        "sources": [("src", "silver_store_master", "store")],
        "stages": [
            {"name": "base", "columns": ["StoreID", "StoreNaturalID"]},
            {"name": "check_dups", "columns": []},
        ],
    }
    classic = {
        **golden,
        "stages": [golden["stages"][0]],
    }
    framework = {
        **golden,
        "stages": [*golden["stages"], {"name": "ensure_sentinels", "columns": []}],
    }

    classic_score = score_yaml_contract(classic, golden)
    framework_score = score_yaml_contract(framework, golden)

    assert not classic_score["passed"]
    assert "stage=check_dups" in classic_score["missing"]
    assert not framework_score["passed"]
    assert framework_score["unexpected_stages"] == ["ensure_sentinels"]


@pytest.mark.asyncio
async def test_file_checkpoint_storage_survives_new_storage_instance(tmp_path):
    parser = _agent("parser", artifacts={"mapping_spec": {"name": "d_store"}})
    generator = _agent("generator", artifacts={"yaml_config": "name: d_store"})
    validator = _agent("validator", artifacts={"validation_results": {"valid": True}})
    storage = _file_storage(tmp_path)
    with (
        patch("data_platform_agents.build.agents.MappingParser", return_value=parser),
        patch("data_platform_agents.build.agents.ConfigGenerator", return_value=generator),
        patch("data_platform_agents.build.agents.PipelineValidator", return_value=validator),
    ):
        workflow = build_mapping_validation_workflow(
            MagicMock(), checkpoint_storage=storage
        )
        async for _ in workflow.run(
            AgentFrameworkState(context=AgentContext(workflow_id="durable")),
            stream=True,
        ):
            pass

    checkpoint_ids = await storage.list_checkpoint_ids(
        workflow_name="mapping-validation-slice"
    )
    reopened = _file_storage(tmp_path)

    assert checkpoint_ids
    assert await reopened.list_checkpoint_ids(
        workflow_name="mapping-validation-slice"
    ) == checkpoint_ids
    assert (await reopened.load(checkpoint_ids[-1])).workflow_name == (
        "mapping-validation-slice"
    )


@pytest.mark.asyncio
async def test_resume_after_parse_does_not_repeat_completed_parser(tmp_path):
    first_parser = _agent("parser", artifacts={"mapping_spec": {"name": "d_store"}})
    first_generator = _agent("generator", artifacts={"yaml_config": "name: d_store"})
    first_validator = _agent("validator", artifacts={"validation_results": {"valid": True}})
    storage = _file_storage(tmp_path)
    with (
        patch("data_platform_agents.build.agents.MappingParser", return_value=first_parser),
        patch("data_platform_agents.build.agents.ConfigGenerator", return_value=first_generator),
        patch("data_platform_agents.build.agents.PipelineValidator", return_value=first_validator),
    ):
        await run_mapping_validation_workflow(
            MagicMock(),
            AgentContext(workflow_id="first"),
            checkpoint_storage=storage,
        )

    checkpoints = await storage.list_checkpoints(
        workflow_name="mapping-validation-slice"
    )
    after_parse = next(cp for cp in checkpoints if cp.iteration_count == 1)
    resumed_parser = _agent("parser")
    resumed_generator = _agent("generator", artifacts={"yaml_config": "name: d_store"})
    resumed_validator = _agent("validator", artifacts={"validation_results": {"valid": True}})
    reopened = _file_storage(tmp_path)
    with (
        patch("data_platform_agents.build.agents.MappingParser", return_value=resumed_parser),
        patch("data_platform_agents.build.agents.ConfigGenerator", return_value=resumed_generator),
        patch("data_platform_agents.build.agents.PipelineValidator", return_value=resumed_validator),
    ):
        resumed = await run_mapping_validation_workflow(
            MagicMock(),
            AgentContext(workflow_id="resume"),
            checkpoint_storage=reopened,
            checkpoint_id=str(after_parse.checkpoint_id),
        )

    resumed_parser.execute.assert_not_awaited()
    resumed_generator.execute.assert_awaited_once()
    resumed_validator.execute.assert_awaited_once()
    assert resumed.completed_steps == [
        "parse_mapping",
        "generate_yaml",
        "validate_schema",
    ]
