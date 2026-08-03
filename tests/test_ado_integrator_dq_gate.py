"""PR safety gates driven by post-build data-quality results."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from data_platform_agents.build.agents.ado_integrator import ADOIntegrator
from data_platform_agents.core.base_agent import AgentContext, AgentStatus


def _context(repo_path) -> AgentContext:
    target = repo_path / "datalake/inputs/gold/fact/f_orders.yaml"
    return AgentContext(
        workflow_id="dq-pr",
        ticket_id="123",
        artifacts={
            "yaml_config": "name: f_orders\nlayer: gold\ntarget_schema: fact\n",
            "table_name": "f_orders",
            "layer": "gold",
            "repo_path": str(repo_path),
            "yaml_uploads": [{"local_path": str(target)}],
        },
    )


@pytest.mark.asyncio
async def test_failed_dq_opens_pr_without_auto_complete_and_comments(
    monkeypatch, mock_runtime, tmp_path
):
    """A red data verdict must remain visible and impossible to auto-merge."""
    client = MagicMock()
    client.get_repository_id.return_value = "repo-id"
    client.commit_files.return_value = "sha"
    client.open_pull_request.return_value = 42
    monkeypatch.setenv("ADO_AUTO_COMPLETE_OBJECT_ID", "agent-object-id")
    monkeypatch.setattr("data_platform_agents.build.tools.ado_tools._get_client", lambda: client)
    monkeypatch.setattr(
        "data_platform_agents.build.tools.yaml_tests.compile_checks",
        lambda *args: [MagicMock(name="check")],
    )
    monkeypatch.setattr("data_platform_agents.build.tools.yaml_tests.wait_for_table", AsyncMock())
    monkeypatch.setattr(
        "data_platform_agents.build.tools.yaml_tests.run_checks",
        AsyncMock(
            return_value=(
                [{"name": "FK_CustomerID sentinel rate", "passed": False}],
                False,
            )
        ),
    )
    monkeypatch.setattr(
        "data_platform_agents.build.tools.yaml_tests.format_markdown",
        lambda *args: "diagnostics",
    )

    result = await ADOIntegrator(mock_runtime).execute("open_pr", _context(tmp_path))

    assert result.status is AgentStatus.COMPLETED
    assert client.open_pull_request.call_args.kwargs["auto_complete_with"] is None
    comment = client.comment_on_pull_request.call_args.args[2]
    assert "FK_CustomerID sentinel rate" in comment
    assert "Auto-complete has been disabled" in comment


@pytest.mark.asyncio
async def test_clean_dq_preserves_auto_complete_and_adds_no_comment(
    monkeypatch, mock_runtime, tmp_path
):
    """A clean build keeps the existing configured auto-complete behaviour."""
    client = MagicMock()
    client.get_repository_id.return_value = "repo-id"
    client.commit_files.return_value = "sha"
    client.open_pull_request.return_value = 42
    monkeypatch.setenv("ADO_AUTO_COMPLETE_OBJECT_ID", "agent-object-id")
    monkeypatch.setattr("data_platform_agents.build.tools.ado_tools._get_client", lambda: client)
    monkeypatch.setattr(
        "data_platform_agents.build.tools.yaml_tests.compile_checks",
        lambda *args: [MagicMock(name="check")],
    )
    monkeypatch.setattr("data_platform_agents.build.tools.yaml_tests.wait_for_table", AsyncMock())
    monkeypatch.setattr(
        "data_platform_agents.build.tools.yaml_tests.run_checks",
        AsyncMock(return_value=([{"name": "row count", "passed": True}], True)),
    )
    monkeypatch.setattr(
        "data_platform_agents.build.tools.yaml_tests.format_markdown",
        lambda *args: "evidence",
    )

    result = await ADOIntegrator(mock_runtime).execute("open_pr", _context(tmp_path))

    assert result.status is AgentStatus.COMPLETED
    assert client.open_pull_request.call_args.kwargs["auto_complete_with"] == "agent-object-id"
    client.comment_on_pull_request.assert_not_called()
