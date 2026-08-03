"""Fresh-stack execution must bind workspace-local Fabric resources."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx

from data_platform_agents.build.agents.executor import Executor
from data_platform_agents.build.tools.fabric_tools import (
    FABRIC_API_BASE,
    FabricClient,
    NotebookRunStatus,
)
from data_platform_agents.core.base_agent import AgentContext, AgentStatus


@pytest.mark.asyncio
async def test_executor_binds_target_lakehouse_and_environment(mock_runtime):
    context = AgentContext(
        workflow_id="wf",
        ticket_id="ticket-1",
        artifacts={
            "workspace_pool": {"silver_ws_id": "ws-silver"},
            "layer": "silver",
            "table_name": "customer",
            "yaml_config": "target_schema: dimension\n",
        },
    )
    notebook = MagicMock(id="notebook-1")
    notebook.name = "silver-template"
    lakehouse = MagicMock(id="lakehouse-1")
    lakehouse.name = "silver"
    environment = MagicMock(id="environment-1")
    environment.name = "silver-env"
    client = MagicMock()
    client.list_items = AsyncMock(side_effect=[[notebook], [lakehouse], [environment]])
    run = MagicMock(
        run_id="run-1",
        status=NotebookRunStatus.COMPLETED,
        duration_seconds=1,
        error_message=None,
        output=None,
    )
    client.execute_notebook = AsyncMock(return_value=run)

    with patch("data_platform_agents.build.tools.fabric_tools.FabricClient", return_value=client):
        result = await Executor(mock_runtime).execute("run", context)

    assert result.status is AgentStatus.COMPLETED
    client.execute_notebook.assert_awaited_once()
    kwargs = client.execute_notebook.await_args.kwargs
    assert kwargs["default_lakehouse"] == {
        "name": "silver",
        "id": "lakehouse-1",
        "workspaceId": "ws-silver",
    }
    assert kwargs["environment"] == {
        "id": "environment-1",
        "workspaceId": "ws-silver",
    }


@pytest.mark.asyncio
@respx.mock
async def test_fabric_run_payload_carries_both_bindings(monkeypatch):
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", "ws-silver")
    fake_token = MagicMock(token="token")
    with patch(
        "data_platform_agents.build.tools.fabric_tools.DefaultAzureCredential"
    ) as credential:
        credential.return_value.get_token.return_value = fake_token
        client = FabricClient()

    route = respx.post(
        f"{FABRIC_API_BASE}/workspaces/ws-silver/items/notebook-1/jobs/instances"
    ).mock(
        return_value=httpx.Response(
            202,
            headers={"Location": "https://example.invalid/jobs/instances/run-1"},
        )
    )
    lakehouse = {"name": "silver", "id": "lakehouse-1", "workspaceId": "ws-silver"}
    environment = {"id": "environment-1", "workspaceId": "ws-silver"}

    run_id = await client._start_notebook_run(
        "notebook-1",
        {"FULL_LOAD": True},
        default_lakehouse=lakehouse,
        environment=environment,
    )

    assert run_id == "run-1"
    payload = json.loads(route.calls[0].request.content)
    assert payload["executionData"]["configuration"] == {
        "defaultLakehouse": lakehouse,
        "environment": environment,
    }
