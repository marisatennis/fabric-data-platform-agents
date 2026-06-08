"""Tests for the Foundry coordinator wrapper.

The Azure AI Foundry SDK is mocked at import time so tests run without the
``foundry`` extras installed.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from data_platform_agents.build.foundry.coordinator import (
    FoundryConfig,
    FoundryCoordinator,
    build_workflow_tool_def,
)


# =============================================================================
# Tool definition
# =============================================================================


class TestBuildWorkflowToolDef:
    def test_returns_function_tool_with_required_params(self):
        tool = build_workflow_tool_def()
        assert tool["type"] == "function"
        fn = tool["function"]
        assert fn["name"] == "run_end_to_end_workflow"
        # required parameters
        required = fn["parameters"]["required"]
        assert set(required) == {"ticket_id", "table_name", "layer"}

    def test_layer_is_constrained_to_silver_or_gold(self):
        tool = build_workflow_tool_def()
        props = tool["function"]["parameters"]["properties"]
        assert props["layer"]["enum"] == ["silver", "gold"]

    def test_run_files_is_array_of_strings(self):
        tool = build_workflow_tool_def()
        props = tool["function"]["parameters"]["properties"]
        assert props["run_files"]["type"] == "array"
        assert props["run_files"]["items"]["type"] == "string"


# =============================================================================
# FoundryConfig
# =============================================================================


class TestFoundryConfig:
    def test_from_env_reads_required_vars(self, monkeypatch):
        monkeypatch.setenv("AZURE_AI_PROJECT_ENDPOINT", "https://proj")
        monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT", "gpt-4o")
        monkeypatch.setenv("REPO_PATH", "/repos/x")
        cfg = FoundryConfig.from_env()
        assert cfg.project_endpoint == "https://proj"
        assert cfg.model_deployment == "gpt-4o"
        assert cfg.repo_path == "/repos/x"
        assert cfg.agent_name == "data-platform-coordinator"  # default

    def test_from_env_missing_required_raises(self, monkeypatch):
        monkeypatch.delenv("AZURE_AI_PROJECT_ENDPOINT", raising=False)
        monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT", "gpt-4o")
        with pytest.raises(KeyError):
            FoundryConfig.from_env()

    def test_custom_agent_name_overrides_default(self, monkeypatch):
        monkeypatch.setenv("AZURE_AI_PROJECT_ENDPOINT", "https://proj")
        monkeypatch.setenv("AZURE_AI_MODEL_DEPLOYMENT", "gpt-4o")
        monkeypatch.setenv("FOUNDRY_AGENT_NAME", "my-agent")
        cfg = FoundryConfig.from_env()
        assert cfg.agent_name == "my-agent"


# =============================================================================
# FoundryCoordinator
# =============================================================================


@pytest.fixture
def coordinator_with_mock_project(monkeypatch):
    """A FoundryCoordinator with a fake AIProjectClient already attached."""
    cfg = FoundryConfig(
        project_endpoint="https://proj",
        model_deployment="gpt-4o",
        agent_name="data-platform-coordinator",
        repo_path="/repos/x",
    )
    # Avoid initialising the real AgentRuntime (needs Anthropic key)
    with patch("data_platform_agents.build.foundry.coordinator.AgentRuntime"):
        coord = FoundryCoordinator(cfg)
    fake_project = MagicMock()
    coord._project = fake_project
    return coord, fake_project


class TestRegisterAgent:
    def test_returns_existing_agent_when_found_by_name(self, coordinator_with_mock_project):
        coord, project = coordinator_with_mock_project
        a = MagicMock(id="agent-1")
        a.name = "data-platform-coordinator"
        project.agents.list_agents.return_value = [a]

        agent_id = coord.register_agent()
        assert agent_id == "agent-1"
        # Should NOT have created a new agent
        project.agents.create_agent.assert_not_called()

    def test_creates_agent_when_missing(self, coordinator_with_mock_project):
        coord, project = coordinator_with_mock_project
        project.agents.list_agents.return_value = []
        created = MagicMock(id="new-id")
        created.name = "data-platform-coordinator"
        project.agents.create_agent.return_value = created

        agent_id = coord.register_agent()
        assert agent_id == "new-id"
        kwargs = project.agents.create_agent.call_args.kwargs
        assert kwargs["model"] == "gpt-4o"
        assert kwargs["name"] == "data-platform-coordinator"
        # The workflow tool def should be registered
        tool_names = [t["function"]["name"] for t in kwargs["tools"]]
        assert "run_end_to_end_workflow" in tool_names


class TestDispatchTicket:
    @pytest.mark.asyncio
    async def test_runs_workflow_on_tool_call_and_returns_summary(
        self, coordinator_with_mock_project, monkeypatch
    ):
        coord, project = coordinator_with_mock_project
        coord._agent_id = "agent-1"

        # Build the polling sequence: requires_action -> completed.
        thread = MagicMock(id="thread-1")
        project.agents.create_thread.return_value = thread

        run_initial = MagicMock(id="run-1", status="queued")
        project.agents.create_run.return_value = run_initial

        # First get_run -> requires_action with one tool call.
        # Second get_run -> completed.
        tool_call = MagicMock()
        tool_call.id = "tc-1"
        tool_call.function.name = "run_end_to_end_workflow"
        tool_call.function.arguments = (
            '{"ticket_id": "12345", "table_name": "d_x", "layer": "gold"}'
        )

        run_requires = MagicMock(id="run-1", status="requires_action")
        run_requires.required_action.submit_tool_outputs.tool_calls = [tool_call]
        run_complete = MagicMock(id="run-1", status="completed")
        project.agents.get_run.side_effect = [run_requires, run_complete]

        # Final assistant message
        msg = MagicMock(role="assistant")
        text = MagicMock()
        text.text.value = "PR opened: #99"
        msg.content = [text]
        project.agents.list_messages.return_value.data = [msg]

        # Patch the workflow so we don't need full plumbing
        with patch(
            "data_platform_agents.build.foundry.coordinator.EndToEndTableWorkflow"
        ) as MockWorkflow:
            workflow_instance = MockWorkflow.return_value
            wf_result = MagicMock()
            wf_result.to_dict.return_value = {"status": "completed", "pr_id": 99}
            workflow_instance.execute = AsyncMock(return_value=wf_result)
            # Make sleeping a no-op
            monkeypatch.setattr(
                "data_platform_agents.build.foundry.coordinator.asyncio.sleep",
                AsyncMock(return_value=None),
            )

            outcome = await coord.dispatch_ticket(
                ticket_id="12345", prompt="ticket 12345 happened"
            )

        # The workflow should have been invoked with parsed tool args
        workflow_instance.execute.assert_awaited_once()
        wf_call = workflow_instance.execute.call_args.kwargs
        assert wf_call["ticket_id"] == "12345"
        assert wf_call["table_name"] == "d_x"
        assert wf_call["layer"] == "gold"

        # Tool output should have been submitted back to Foundry
        submit_kwargs = project.agents.submit_tool_outputs_to_run.call_args.kwargs
        outputs = submit_kwargs["tool_outputs"]
        assert outputs[0]["tool_call_id"] == "tc-1"
        assert '"pr_id": 99' in outputs[0]["output"]

        # The dispatch return includes the final summary text
        assert outcome["status"] == "completed"
        assert outcome["summary"] == "PR opened: #99"

    @pytest.mark.asyncio
    async def test_unknown_tool_call_returns_error_to_foundry(
        self, coordinator_with_mock_project, monkeypatch
    ):
        coord, project = coordinator_with_mock_project
        coord._agent_id = "agent-1"
        project.agents.create_thread.return_value = MagicMock(id="t")
        project.agents.create_run.return_value = MagicMock(id="r", status="queued")

        unknown = MagicMock()
        unknown.id = "tc"
        unknown.function.name = "frobnicate"
        unknown.function.arguments = "{}"
        req = MagicMock(status="requires_action")
        req.required_action.submit_tool_outputs.tool_calls = [unknown]
        done = MagicMock(status="completed")
        project.agents.get_run.side_effect = [req, done]
        project.agents.list_messages.return_value.data = []

        monkeypatch.setattr(
            "data_platform_agents.build.foundry.coordinator.asyncio.sleep",
            AsyncMock(return_value=None),
        )

        await coord.dispatch_ticket(ticket_id="1", prompt="x")
        outputs = project.agents.submit_tool_outputs_to_run.call_args.kwargs["tool_outputs"]
        assert "unknown tool" in outputs[0]["output"]
