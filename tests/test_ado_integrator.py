"""Focused tests for deterministic ADO integration behavior."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from data_platform_agents.build.agents.ado_integrator import ADOIntegrator
from data_platform_agents.core.base_agent import AgentContext


def _context(repo: Path, target: Path) -> AgentContext:
    return AgentContext(
        workflow_id="test",
        ticket_id="123",
        artifacts={
            "repo_path": str(repo),
            "yaml_uploads": [{"local_path": str(target)}],
        },
    )


def test_pr_path_is_relative_to_engagement_repo(monkeypatch, tmp_path):
    repo = tmp_path / "engagement"
    target = repo / "datalake/inputs/silver/crm/customer.yaml"
    monkeypatch.setenv("REPO_PATH", str(repo))

    assert ADOIntegrator._pr_repo_path(_context(repo, target)) == (
        "datalake/inputs/silver/crm/customer.yaml"
    )


def test_pr_path_rejects_file_outside_engagement_repo(monkeypatch, tmp_path):
    repo = tmp_path / "engagement"
    monkeypatch.setenv("REPO_PATH", str(repo))

    with pytest.raises(ValueError, match="outside engagement repo"):
        ADOIntegrator._pr_repo_path(_context(repo, tmp_path / "other/table.yaml"))


@pytest.mark.asyncio
async def test_update_progress_uses_discovered_state(monkeypatch, mock_runtime):
    client = MagicMock()
    client.project = "Project"
    client.get_work_item.return_value = SimpleNamespace(type="Task", state="To Do")
    client.wit_client.get_work_item_type_states.return_value = [
        SimpleNamespace(name="To Do"),
        SimpleNamespace(name="Doing"),
        SimpleNamespace(name="Done"),
    ]
    monkeypatch.setattr(
        "data_platform_agents.build.tools.ado_tools._get_client", lambda: client
    )

    result = await ADOIntegrator(mock_runtime).update_progress(
        ticket_id=123,
        status="doing",
        completed_tasks=[],
        in_progress_tasks=["Build"],
    )

    assert result.success
    client.update_work_item.assert_called_once_with(123, state="Doing")
    client.add_comment.assert_called_once()
    assert result.output["state"] == "Doing"


@pytest.mark.asyncio
async def test_update_progress_keeps_state_when_discovery_fails(
    monkeypatch, mock_runtime
):
    client = MagicMock()
    client.project = "Project"
    client.get_work_item.return_value = SimpleNamespace(type="Task", state="Custom")
    client.wit_client.get_work_item_type_states.side_effect = RuntimeError("offline")
    monkeypatch.setattr(
        "data_platform_agents.build.tools.ado_tools._get_client", lambda: client
    )

    result = await ADOIntegrator(mock_runtime).update_progress(
        ticket_id=123,
        status="unknown",
        completed_tasks=["Build"],
        in_progress_tasks=[],
    )

    assert result.success
    client.update_work_item.assert_not_called()
    client.add_comment.assert_called_once()
    assert result.output["state"] == "Custom"
