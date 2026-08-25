"""Retry classification and Loop B retry-bound tests."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from data_platform_agents.build.tools.failure_classifier import (
    classify_build_failure,
)
from data_platform_agents.build.workflows.end_to_end_table import (
    EndToEndTableWorkflow,
)
from data_platform_agents.core.base_agent import AgentContext


@pytest.mark.parametrize(
    "error",
    [
        "HTTP status 429 Too Many Requests",
        "Fabric RequestThrottled",
        "HTTP 503 Service Unavailable",
        "CapacityNotAvailable",
        "System_Cancelled_Session_Statements_Failed",
    ],
)
def test_transient_backend_and_fabric_failures_are_retryable(error):
    """Only failures likely to recover without changing YAML should consume retries."""
    assert classify_build_failure(error).retryable is True


@pytest.mark.parametrize(
    "error",
    [
        "pyspark.sql.AnalysisException: UNRESOLVED_COLUMN customer_id",
        "YAML schema validation failed",
        "ValueError: invalid config",
        "an unknown permanent failure",
    ],
)
def test_deterministic_and_unknown_failures_are_not_retryable(error):
    """Bad inputs and unknowns must escalate instead of repeating costly LLM work."""
    assert classify_build_failure(error).retryable is False


def test_structured_failure_is_classified_without_crashing():
    classification = classify_build_failure(
        {"status": "Failed", "message": "HTTP status 503: service unavailable"}
    )

    assert classification.retryable is True
    assert classification.category == "transient_http"
    assert classification.matched == "503"


def _yaml(tmp_path: Path) -> Path:
    path = tmp_path / "table.yaml"
    path.write_text(
        "name: customer\n"
        "layer: silver\n"
        "extensions:\n"
        "  source_system: salesforce\n",
        encoding="utf-8",
    )
    return path


async def _execute_with_failure(workflow, tmp_path, error):
    calls: list[str] = []

    async def run_step(result, context, agent, step_name, task):
        calls.append(step_name)
        if step_name.startswith("run_silver"):
            context.artifacts["silver_run"] = {"error_message": error}
            return False
        return True

    with (
        patch.object(
            workflow,
            "_resolve_dependencies",
            AsyncMock(return_value=(True, "ok")),
        ),
        patch.object(workflow, "_route_yaml_for_upload", return_value=(True, "ok")),
        patch.object(workflow, "_run_step", side_effect=run_step),
        patch.object(
            workflow,
            "_escalate",
            side_effect=lambda result, context, agents, reason: workflow._finalize_result(
                result, success=False, error=reason
            ),
        ),
    ):
        result = await workflow.execute(
            request="test",
            ticket_id="0",
            repo_path=str(tmp_path),
            table_name="customer",
            layer="silver",
            from_yaml=str(_yaml(tmp_path)),
            skip_pr=True,
        )
    return result, calls


@pytest.mark.asyncio
async def test_non_retryable_failure_escalates_on_first_attempt(mock_runtime, tmp_path):
    """A schema error cannot heal, so Loop B must not call DebugEngineer."""
    workflow = EndToEndTableWorkflow(mock_runtime)

    result, calls = await _execute_with_failure(
        workflow,
        tmp_path,
        "AnalysisException: UNRESOLVED_COLUMN customer_id",
    )

    assert calls.count("run_silver_attempt_1") == 1
    assert not any(name.startswith("run_silver_attempt_2") for name in calls)
    assert not any(name.startswith("debug_run") for name in calls)
    assert "non_retryable" in result.error


@pytest.mark.asyncio
async def test_retryable_failure_uses_existing_retry_bound(mock_runtime, tmp_path):
    """Throttling may recover, but retries must remain bounded at four attempts."""
    workflow = EndToEndTableWorkflow(mock_runtime)

    result, calls = await _execute_with_failure(
        workflow,
        tmp_path,
        "HTTP status 503 Service Unavailable",
    )

    assert len([name for name in calls if name.startswith("run_silver_attempt_")]) == 4
    assert len([name for name in calls if name.startswith("debug_run_attempt_")]) == 3
    assert result.error == "silver_run_failed"


def test_no_external_writes_suppresses_escalation(mock_runtime):
    workflow = EndToEndTableWorkflow(mock_runtime)
    result = workflow._create_result("test")
    context = AgentContext(
        workflow_id=result.workflow_id,
        ticket_id="58252",
        metadata={"no_external_writes": True},
    )
    ado = AsyncMock()

    failed = workflow._escalate(
        result, context, {"ADOIntegrator": ado}, "planted failure"
    )

    assert failed.error == "planted failure"
    assert failed.artifacts["suppressed_side_effects"] == [
        {
            "channel": "ADOIntegrator",
            "action": "escalate",
            "reason": "planted failure",
        }
    ]
    ado.execute.assert_not_called()
