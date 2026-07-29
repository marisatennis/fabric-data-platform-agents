"""Cell-level notebook diagnostics threaded into DebugEngineer prompts."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from data_platform_agents.build.agents.debug_engineer import DebugEngineer
from data_platform_agents.build.agents.executor import Executor
from data_platform_agents.core.base_agent import AgentContext, AgentStatus


SPARK_TRACEBACK = """Traceback (most recent call last):
  File "/lakehouse/default/notebook.py", line 42, in <module>
    df.select("missing_column")
pyspark.errors.exceptions.captured.AnalysisException: UNRESOLVED_COLUMN missing_column
"""


@pytest.mark.asyncio
async def test_executor_surfaces_cell_traceback_for_downstream_debugger(mock_runtime):
    """A generic Fabric job failure is useless when the cell output has the cause."""
    from data_platform_agents.build.tools.fabric_tools import NotebookRunStatus

    context = AgentContext(
        workflow_id="traceback",
        artifacts={
            "workspace_pool": {"silver_ws_id": "ws-silver"},
            "layer": "silver",
            "table_name": "customer",
            "yaml_config": "target_schema: dimension",
        },
    )
    client = MagicMock()
    notebook = MagicMock(id="template")
    notebook.name = "silver-template"
    client.list_items = AsyncMock(return_value=[notebook])
    run = MagicMock()
    run.run_id = "run-1"
    run.status = NotebookRunStatus.FAILED
    run.duration_seconds = 2
    run.error_message = "System_Cancelled_Session_Statements_Failed"
    run.output = {"cells": [{"error": SPARK_TRACEBACK}]}
    client.execute_notebook = AsyncMock(return_value=run)

    with patch(
        "data_platform_agents.build.tools.fabric_tools.FabricClient",
        return_value=client,
    ):
        result = await Executor(mock_runtime).execute("run", context)

    assert result.status is AgentStatus.FAILED
    assert result.artifacts["stack_trace"] == SPARK_TRACEBACK


def test_debug_prompt_contains_actual_spark_traceback(mock_runtime):
    """Loop B must reason over the driver cause rather than repeat a broken YAML."""
    context = AgentContext(
        workflow_id="debug",
        artifacts={
            "error_message": "System_Cancelled_Session_Statements_Failed",
            "stack_trace": SPARK_TRACEBACK,
        },
    )

    prompt = DebugEngineer(mock_runtime)._build_debug_prompt(
        "Interpret the failed run",
        context,
    )

    assert "System_Cancelled_Session_Statements_Failed" in prompt
    assert "AnalysisException: UNRESOLVED_COLUMN missing_column" in prompt


def test_debug_prompt_without_traceback_keeps_existing_error_context(mock_runtime):
    """Older Fabric responses without cell output must still degrade gracefully."""
    context = AgentContext(
        workflow_id="debug",
        artifacts={"error_message": "job failed"},
    )

    prompt = DebugEngineer(mock_runtime)._build_debug_prompt("analyse", context)

    assert "job failed" in prompt
    assert "## Stack Trace" not in prompt
