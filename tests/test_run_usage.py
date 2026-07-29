"""Run-level model usage accounting tests."""

from unittest.mock import patch

import pytest

from data_platform_agents.build.workflows.base import BaseWorkflow
from data_platform_agents.core.backends.base import LLMBackend
from data_platform_agents.core.runtime import AgentRuntime


class _UsageBackend(LLMBackend):
    name = "usage-test"

    def __init__(self) -> None:
        self.responses = [
            {
                "content": "one",
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 4,
                    "total_tokens": 14,
                },
            },
            {
                "content": "two",
                "usage": {
                    "prompt_tokens": 7,
                    "completion_tokens": 3,
                    "total_tokens": 10,
                },
            },
            {
                "content": "three",
                "usage": {
                    "prompt_tokens": 2,
                    "completion_tokens": 1,
                    "total_tokens": 3,
                },
            },
        ]

    async def call_model(self, **kwargs):
        return self.responses.pop(0)


class _ReportWorkflow(BaseWorkflow):
    async def execute(self, request, ticket_id=None, **kwargs):
        raise NotImplementedError


@pytest.mark.asyncio
async def test_multi_agent_usage_is_accumulated_into_run_report(tmp_path):
    """Engagement cost needs calls, tokens, and latency grouped by responsible agent."""
    runtime = AgentRuntime(
        config_path=tmp_path / "missing.yaml",
        backend=_UsageBackend(),
    )
    workflow = _ReportWorkflow(runtime)
    result = workflow._create_result("usage-test")
    workflow._add_step(result, "extract", "Extractor")
    workflow._add_step(result, "maintain", "Maintainer")
    workflow._add_step(result, "deterministic", "ZeroCallAgent")

    with patch(
        "data_platform_agents.core.runtime.time.perf_counter_ns",
        side_effect=[
            1_000_000_000,
            1_012_000_000,
            2_000_000_000,
            2_020_000_000,
            3_000_000_000,
            3_005_000_000,
        ],
    ):
        await runtime.call_model([], agent_name="Extractor")
        await runtime.call_model([], agent_name="Extractor")
        await runtime.call_model([], agent_name="Maintainer")

    report = workflow._finalize_result(result, success=True).to_dict()

    assert report["model_usage"]["by_agent"]["Extractor"] == {
        "calls": 2,
        "tokens_in": 17,
        "tokens_out": 7,
        "total_tokens": 24,
        "duration_ms": 32,
    }
    assert report["model_usage"]["by_agent"]["Maintainer"]["total_tokens"] == 3
    assert report["model_usage"]["by_agent"]["ZeroCallAgent"] == {
        "calls": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "total_tokens": 0,
        "duration_ms": 0,
    }
    assert report["model_usage"]["totals"] == {
        "calls": 3,
        "tokens_in": 19,
        "tokens_out": 8,
        "total_tokens": 27,
        "duration_ms": 37,
    }


def test_usage_snapshot_is_detached_from_runtime_state(tmp_path):
    """Report consumers must not be able to mutate accounting for later readers."""
    runtime = AgentRuntime(
        config_path=tmp_path / "missing.yaml",
        backend=_UsageBackend(),
    )

    snapshot = runtime.usage_snapshot(agent_names=["ZeroCallAgent"])
    snapshot["by_agent"]["ZeroCallAgent"]["calls"] = 99

    assert runtime.usage_snapshot(["ZeroCallAgent"])["by_agent"]["ZeroCallAgent"]["calls"] == 0
