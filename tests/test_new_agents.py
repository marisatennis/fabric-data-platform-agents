"""Tests for the five Phase-2 agents.

These agents are deterministic glue around the Phase-1 tools, so the tests
mock the tools (FabricClient, LakehouseQuery) and assert the agents:
  - read the right context.artifacts
  - call the right tool methods with the right arguments
  - return AgentResult with the expected status/output/artifacts
  - handle missing context gracefully
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from data_platform_agents.build.agents import (
    Executor,
    FabricUploader,
    Observer,
    Reconciler,
    WorkspacePoolManager,
)
from data_platform_agents.core.base_agent import AgentContext, AgentStatus


# =============================================================================
# Shared fixtures
# =============================================================================


@pytest.fixture
def context():
    """Bare-bones AgentContext."""
    return AgentContext(workflow_id="wf-test", ticket_id="12345")


@pytest.fixture
def pool_artifact():
    """A leased workspace pool the FabricUploader / Executor expect."""
    return {
        "pool_id": "pool-1",
        "bronze_ws_id": "ws-bronze",
        "silver_ws_id": "ws-silver",
        "gold_ws_id": "ws-gold",
        "log_ws_id": "ws-log",
        "reporting_ws_id": "ws-reporting",
        "leased_at": "2026-05-13T10:00:00+00:00",
    }


# =============================================================================
# WorkspacePoolManager
# =============================================================================


class TestWorkspacePoolManager:
    @pytest.mark.asyncio
    async def test_unknown_task_returns_failed(self, mock_runtime, context):
        agent = WorkspacePoolManager(mock_runtime)
        result = await agent.execute(task="frobnicate", context=context)
        assert result.status == AgentStatus.FAILED
        assert "Unknown task" in result.error

    @pytest.mark.asyncio
    async def test_lease_requires_ticket_id(self, mock_runtime):
        agent = WorkspacePoolManager(mock_runtime)
        ctx = AgentContext(workflow_id="wf", ticket_id=None)
        # Need to patch LakehouseQuery since the agent imports inside execute()
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery"):
            result = await agent.execute(task="lease", context=ctx)
        assert result.status == AgentStatus.FAILED
        assert "ticket_id" in result.error

    @pytest.mark.asyncio
    async def test_lease_picks_free_pool_and_stores_in_artifacts(self, mock_runtime, context):
        agent = WorkspacePoolManager(mock_runtime)

        # Mock the LakehouseQuery._connect() context manager + cursor
        fake_row = (
            "pool-1", "ws-bronze", "ws-silver", "ws-gold", "ws-log", "ws-reporting",
        )
        cursor = MagicMock()
        cursor.fetchone.return_value = fake_row
        conn = MagicMock()
        conn.cursor.return_value = cursor
        conn.__enter__ = MagicMock(return_value=conn)
        conn.__exit__ = MagicMock(return_value=False)

        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery") as MockLH:
            instance = MockLH.return_value
            instance._connect.return_value = conn
            result = await agent.execute(task="lease", context=context)

        assert result.status == AgentStatus.COMPLETED
        assert result.output["pool_id"] == "pool-1"
        assert result.artifacts["workspace_pool"]["silver_ws_id"] == "ws-silver"
        # UPDATE statement was called with the ticket id as a parameter
        call_args = cursor.execute.call_args
        assert "agent_pool_state" in call_args[0][0]
        assert call_args[0][1][0] == "12345"

    @pytest.mark.asyncio
    async def test_lease_with_no_available_pools_fails(self, mock_runtime, context):
        agent = WorkspacePoolManager(mock_runtime)
        cursor = MagicMock()
        cursor.fetchone.return_value = None
        conn = MagicMock()
        conn.cursor.return_value = cursor
        conn.__enter__ = MagicMock(return_value=conn)
        conn.__exit__ = MagicMock(return_value=False)

        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery") as MockLH:
            MockLH.return_value._connect.return_value = conn
            result = await agent.execute(task="lease", context=context)

        assert result.status == AgentStatus.FAILED
        assert "No available pool" in result.error

    @pytest.mark.asyncio
    async def test_release_marks_pool_available(self, mock_runtime, context, pool_artifact):
        agent = WorkspacePoolManager(mock_runtime)
        context.artifacts["workspace_pool"] = pool_artifact

        cursor = MagicMock()
        conn = MagicMock()
        conn.cursor.return_value = cursor
        conn.__enter__ = MagicMock(return_value=conn)
        conn.__exit__ = MagicMock(return_value=False)

        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery") as MockLH:
            MockLH.return_value._connect.return_value = conn
            result = await agent.execute(task="release", context=context)

        assert result.status == AgentStatus.COMPLETED
        assert result.output["pool_id"] == "pool-1"
        sql = cursor.execute.call_args[0][0]
        assert "status='available'" in sql
        assert cursor.execute.call_args[0][1][1] == "pool-1"

    @pytest.mark.asyncio
    async def test_release_without_pool_artifact_fails(self, mock_runtime, context):
        agent = WorkspacePoolManager(mock_runtime)
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery"):
            result = await agent.execute(task="release", context=context)
        assert result.status == AgentStatus.FAILED
        assert "workspace_pool" in result.error


# =============================================================================
# FabricUploader
# =============================================================================


class TestFabricUploader:
    @pytest.mark.asyncio
    async def test_missing_pool_artifact_fails(self, mock_runtime, context):
        agent = FabricUploader(mock_runtime)
        result = await agent.execute(task="upload", context=context)
        assert result.status == AgentStatus.FAILED
        assert "workspace_pool" in result.error

    @pytest.mark.asyncio
    async def test_uploads_yamls_to_target_layer_lakehouse(
        self, mock_runtime, context, pool_artifact, tmp_path
    ):
        agent = FabricUploader(mock_runtime)
        yaml_path = tmp_path / "customer.yaml"
        yaml_path.write_text("name: customer\n")

        context.artifacts["workspace_pool"] = pool_artifact
        context.artifacts["yaml_uploads"] = [
            {
                "local_path": str(yaml_path),
                "layer": "silver",
                "remote_path": "inputs/silver/customer.yaml",
            }
        ]

        client = MagicMock()
        lh_item = MagicMock(id="lh-silver", type="Lakehouse")
        lh_item.name = "silver"  # MagicMock(name=...) sets the mock's repr name, not the attribute
        client.list_items = AsyncMock(return_value=[lh_item])
        client.upload_to_lakehouse_files = AsyncMock(return_value=None)

        with patch("data_platform_agents.build.tools.fabric_tools.FabricClient", return_value=client):
            result = await agent.execute(task="upload", context=context)

        assert result.status == AgentStatus.COMPLETED
        assert result.output["yamls_uploaded"] == 1
        assert result.output["items_uploaded"] == 0
        client.upload_to_lakehouse_files.assert_awaited_once()
        call_kwargs = client.upload_to_lakehouse_files.call_args.kwargs
        assert call_kwargs["lakehouse_id"] == "lh-silver"
        assert call_kwargs["workspace_id"] == "ws-silver"
        assert call_kwargs["remote_path"] == "inputs/silver/customer.yaml"

    @pytest.mark.asyncio
    async def test_missing_target_lakehouse_fails(
        self, mock_runtime, context, pool_artifact, tmp_path
    ):
        agent = FabricUploader(mock_runtime)
        yaml_path = tmp_path / "x.yaml"
        yaml_path.write_text("name: x")
        context.artifacts["workspace_pool"] = pool_artifact
        context.artifacts["yaml_uploads"] = [
            {"local_path": str(yaml_path), "layer": "silver", "remote_path": "x.yaml"}
        ]

        client = MagicMock()
        # No lakehouse named "silver" in the workspace
        client.list_items = AsyncMock(return_value=[])
        with patch("data_platform_agents.build.tools.fabric_tools.FabricClient", return_value=client):
            result = await agent.execute(task="upload", context=context)

        assert result.status == AgentStatus.FAILED
        assert "Lakehouse 'silver' not found" in result.error

    @pytest.mark.asyncio
    async def test_item_uploads_call_upsert(self, mock_runtime, context, pool_artifact, tmp_path):
        agent = FabricUploader(mock_runtime)
        item_dir = tmp_path / "my.Notebook"
        item_dir.mkdir()
        (item_dir / "notebook-content.py").write_text("# notebook")

        context.artifacts["workspace_pool"] = pool_artifact
        context.artifacts["item_uploads"] = [
            {"local_dir": str(item_dir), "layer": "gold", "item_type": "Notebook"}
        ]

        client = MagicMock()
        client.upsert_item = AsyncMock(return_value=MagicMock(id="nb-1"))
        with patch("data_platform_agents.build.tools.fabric_tools.FabricClient", return_value=client):
            result = await agent.execute(task="upload", context=context)

        assert result.status == AgentStatus.COMPLETED
        assert result.output["items_uploaded"] == 1
        client.upsert_item.assert_awaited_once()
        assert client.upsert_item.call_args.kwargs["workspace_id"] == "ws-gold"
        assert client.upsert_item.call_args.kwargs["item_type"] == "Notebook"


# =============================================================================
# Executor
# =============================================================================


class TestExecutor:
    @pytest.mark.asyncio
    async def test_missing_pool_or_invalid_layer_fails(self, mock_runtime, context):
        agent = Executor(mock_runtime)
        # No pool
        result = await agent.execute(task="run", context=context)
        assert result.status == AgentStatus.FAILED

        # Invalid layer
        ctx2 = AgentContext(workflow_id="wf", ticket_id="1")
        ctx2.artifacts["workspace_pool"] = {"silver_ws_id": "x", "gold_ws_id": "y"}
        ctx2.artifacts["layer"] = "bronze"
        result2 = await agent.execute(task="run", context=ctx2)
        assert result2.status == AgentStatus.FAILED

    @pytest.mark.asyncio
    async def test_run_succeeds_emits_load_id(self, mock_runtime, context, pool_artifact):
        agent = Executor(mock_runtime)
        context.artifacts["workspace_pool"] = pool_artifact
        context.artifacts["layer"] = "silver"
        context.artifacts["table_name"] = "customer"
        context.artifacts["yaml_config"] = "target_schema: pos\n"

        from data_platform_agents.build.tools.fabric_tools import NotebookRunStatus

        client = MagicMock()
        nb = MagicMock(id="nb-silver-template", type="Notebook")
        nb.name = "silver-template"
        lakehouse = MagicMock(id="lh-silver")
        lakehouse.name = "silver"
        environment = MagicMock(id="env-silver")
        environment.name = "silver-env"
        client.list_items = AsyncMock(side_effect=[[nb], [lakehouse], [environment]])
        run_result = MagicMock()
        run_result.run_id = "run-abc"
        run_result.status = NotebookRunStatus.COMPLETED
        run_result.duration_seconds = 123
        run_result.error_message = None
        client.execute_notebook = AsyncMock(return_value=run_result)

        with patch("data_platform_agents.build.tools.fabric_tools.FabricClient", return_value=client):
            result = await agent.execute(task="run", context=context)

        assert result.status == AgentStatus.COMPLETED
        assert result.output["run_id"] == "run-abc"
        assert result.output["layer"] == "silver"
        assert result.output["status"] == "Completed"
        # load_id is a uuid; just check it was generated
        assert len(result.output["load_id"]) == 36
        # The per-table template receives a concrete file path and run id.
        params = client.execute_notebook.call_args.kwargs["parameters"]
        assert params["FILE_PATH"].endswith("/inputs/silver/pos/customer.yaml")
        assert params["RUN_ID"] == result.output["load_id"]
        assert client.execute_notebook.call_args.kwargs["default_lakehouse"] == {
            "name": "silver", "id": "lh-silver", "workspaceId": "ws-silver"
        }
        assert client.execute_notebook.call_args.kwargs["environment"] == {
            "id": "env-silver", "workspaceId": "ws-silver"
        }

    @pytest.mark.asyncio
    async def test_missing_orchestrator_notebook_fails(self, mock_runtime, context, pool_artifact):
        agent = Executor(mock_runtime)
        context.artifacts["workspace_pool"] = pool_artifact
        context.artifacts["layer"] = "gold"

        client = MagicMock()
        client.list_items = AsyncMock(return_value=[])
        with patch("data_platform_agents.build.tools.fabric_tools.FabricClient", return_value=client):
            result = await agent.execute(task="run", context=context)

        assert result.status == AgentStatus.FAILED
        assert "gold-template" in result.error

    @pytest.mark.asyncio
    async def test_run_failed_status_is_propagated(self, mock_runtime, context, pool_artifact):
        agent = Executor(mock_runtime)
        context.artifacts["workspace_pool"] = pool_artifact
        context.artifacts["layer"] = "gold"
        context.artifacts["table_name"] = "d_customer"

        from data_platform_agents.build.tools.fabric_tools import NotebookRunStatus

        client = MagicMock()
        nb = MagicMock(id="n", type="Notebook")
        nb.name = "gold-template"
        lakehouse = MagicMock(id="lh-gold")
        lakehouse.name = "gold"
        environment = MagicMock(id="env-gold")
        environment.name = "gold-env"
        client.list_items = AsyncMock(side_effect=[[nb], [lakehouse], [environment]])
        run_result = MagicMock()
        run_result.run_id = "r"
        run_result.status = NotebookRunStatus.FAILED
        run_result.duration_seconds = 5
        run_result.error_message = "boom"
        client.execute_notebook = AsyncMock(return_value=run_result)

        with patch("data_platform_agents.build.tools.fabric_tools.FabricClient", return_value=client):
            result = await agent.execute(task="run", context=context)

        assert result.status == AgentStatus.FAILED
        assert result.error == "boom"


# =============================================================================
# Observer
# =============================================================================


class TestObserver:
    @pytest.mark.asyncio
    async def test_missing_table_or_load_id_fails(self, mock_runtime, context):
        agent = Observer(mock_runtime)
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery"):
            result = await agent.execute(task="observe", context=context)
        assert result.status == AgentStatus.FAILED
        assert "table_name or load_id" in result.error

    @pytest.mark.asyncio
    async def test_pass_verdict_when_run_succeeded_and_no_unresolved_fks(self, mock_runtime, context):
        agent = Observer(mock_runtime)
        context.artifacts["table_name"] = "d_contact"
        context.artifacts["load_id"] = "load-1"

        lh_instance = MagicMock()
        lh_instance.get_run_metrics.return_value = [{"status": "succeeded", "rows": 1000}]
        lh_instance.get_dq_violations.return_value = {
            "nulls": [], "invalid": [], "unresolved_fks": [],
        }
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="observe", context=context)

        assert result.status == AgentStatus.COMPLETED
        assert result.output["verdict"] == "pass"
        assert result.artifacts["observation_report"]["verdict"] == "pass"

    @pytest.mark.asyncio
    async def test_empty_metrics_falls_through_to_pass_no_metrics(self, mock_runtime, context):
        """Pre-#56366: empty run_rows produced verdict='no_run' which then
        thrashed Loop B. Post-#56366: empty rows trigger the same
        no-observability fallback as a missing table (pass_no_metrics).
        Tighten back to a real signal once #56385 lands."""
        agent = Observer(mock_runtime)
        context.artifacts["table_name"] = "t"
        context.artifacts["load_id"] = "missing"

        lh_instance = MagicMock()
        lh_instance.get_run_metrics.return_value = []
        lh_instance.get_dq_violations.return_value = {"nulls": [], "invalid": [], "unresolved_fks": []}
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="observe", context=context)

        assert result.output["verdict"] == "pass_no_metrics"

    @pytest.mark.asyncio
    async def test_run_failed_verdict_when_status_not_succeeded(self, mock_runtime, context):
        agent = Observer(mock_runtime)
        context.artifacts["table_name"] = "t"
        context.artifacts["load_id"] = "l"

        lh_instance = MagicMock()
        lh_instance.get_run_metrics.return_value = [{"status": "failed", "error": "x"}]
        lh_instance.get_dq_violations.return_value = {"nulls": [], "invalid": [], "unresolved_fks": []}
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="observe", context=context)

        assert result.output["verdict"] == "run_failed"

    @pytest.mark.asyncio
    async def test_unresolved_fks_verdict_when_dq_has_unresolved(self, mock_runtime, context):
        agent = Observer(mock_runtime)
        context.artifacts["table_name"] = "t"
        context.artifacts["load_id"] = "l"

        lh_instance = MagicMock()
        lh_instance.get_run_metrics.return_value = [{"status": "succeeded"}]
        lh_instance.get_dq_violations.return_value = {
            "nulls": [], "invalid": [], "unresolved_fks": [{"fk_id": "NO_IFA_42"}],
        }
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="observe", context=context)

        assert result.output["verdict"] == "unresolved_fks"
        assert result.output["dq_counts"]["unresolved_fks"] == 1

    @pytest.mark.asyncio
    async def test_samples_are_capped_to_keep_context_small(self, mock_runtime, context):
        agent = Observer(mock_runtime)
        context.artifacts["table_name"] = "t"
        context.artifacts["load_id"] = "l"

        many_violations = [{"row": i} for i in range(50)]
        lh_instance = MagicMock()
        lh_instance.get_run_metrics.return_value = [{"status": "succeeded"}]
        lh_instance.get_dq_violations.return_value = {
            "nulls": many_violations, "invalid": [], "unresolved_fks": [],
        }
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="observe", context=context)

        assert len(result.output["dq_samples"]["nulls"]) == 5
        assert result.output["dq_counts"]["nulls"] == 50

    @pytest.mark.asyncio
    async def test_pass_when_run_metrics_present_but_dq_tables_missing(self, mock_runtime, context):
        """Meridian's case (ADO #56366): run_metrics exists, dq_* are
        absent. Observer must NOT fall through to pass_no_metrics — it
        should report verdict=pass because the run succeeded and we have
        the data the engagement actually logs."""
        agent = Observer(mock_runtime)
        context.artifacts["table_name"] = "user"
        context.artifacts["load_id"] = "load-meridian-1"

        lh_instance = MagicMock()
        lh_instance.get_run_metrics.return_value = [{"status": "succeeded", "rows": 12}]
        # get_dq_violations now tolerates per-table missing internally and
        # returns empty lists for the absent ones.
        lh_instance.get_dq_violations.return_value = {
            "nulls": [], "invalid": [], "unresolved_fks": [],
        }
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="observe", context=context)

        assert result.output["verdict"] == "pass"
        assert result.output["log_layer_available"] is True

    @pytest.mark.asyncio
    async def test_pass_no_metrics_when_run_metrics_table_missing(self, mock_runtime, context):
        """When the spine table itself (deltagen_run_metrics) is absent we
        still need to fall back to pass_no_metrics — the workflow has no
        observability to act on."""
        agent = Observer(mock_runtime)
        context.artifacts["table_name"] = "user"
        context.artifacts["load_id"] = "load-x"

        lh_instance = MagicMock()
        lh_instance.get_run_metrics.side_effect = RuntimeError(
            "('42S02', \"[42S02] Invalid object name 'log.deltagen_run_metrics'.\")"
        )
        # No dq query should happen if run_metrics raises — but stub it so
        # any accidental call would be visible.
        lh_instance.get_dq_violations.return_value = {}
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="observe", context=context)

        assert result.output["verdict"] == "pass_no_metrics"
        assert result.output["log_layer_available"] is False
        lh_instance.get_dq_violations.assert_not_called()

    @pytest.mark.asyncio
    async def test_pass_no_metrics_when_run_metrics_returns_no_rows(self, mock_runtime, context):
        """run_metrics table exists but no row matched the lookup (the most
        common cause today is the table-name-prefix mismatch tracked in
        ADO #56385). Treat the same as 'no observability' so the workflow
        doesn't thrash Loop B on a build that actually succeeded."""
        agent = Observer(mock_runtime)
        context.artifacts["table_name"] = "user"
        context.artifacts["load_id"] = "load-no-row"

        lh_instance = MagicMock()
        lh_instance.get_run_metrics.return_value = []
        lh_instance.get_dq_violations.return_value = {}
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="observe", context=context)

        assert result.output["verdict"] == "pass_no_metrics"
        assert result.output["log_layer_available"] is False
        lh_instance.get_dq_violations.assert_not_called()


# =============================================================================
# Reconciler
# =============================================================================


class TestReconciler:
    @pytest.mark.asyncio
    async def test_missing_table_name_fails(self, mock_runtime, context):
        agent = Reconciler(mock_runtime)
        result = await agent.execute(task="reconcile", context=context)
        assert result.status == AgentStatus.FAILED
        assert "table_name" in result.error

    @pytest.mark.asyncio
    async def test_ticket_source_wins_over_repo(self, mock_runtime, context, tmp_path):
        agent = Reconciler(mock_runtime)
        context.artifacts["table_name"] = "d_x"
        context.artifacts["repo_path"] = str(tmp_path)
        context.artifacts["ticket_recon_yaml"] = (
            "table: d_x\nschema: gold\nassertions:\n  row_count_min: 1\n"
        )
        # Also drop a repo file -- ticket should still win
        recon_dir = tmp_path / "design" / "reconciliation"
        recon_dir.mkdir(parents=True)
        (recon_dir / "d_x.yaml").write_text(
            "table: d_x\nschema: gold\nassertions:\n  row_count_min: 999999\n"
        )

        lh_instance = MagicMock()
        lh_instance.get_row_count.return_value = 100
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="reconcile", context=context)

        assert result.status == AgentStatus.COMPLETED  # row_count_min=1, actual=100 -> pass
        assert result.output["spec_source"] == "ticket"

    @pytest.mark.asyncio
    async def test_repo_source_used_when_no_ticket_spec(self, mock_runtime, context, tmp_path):
        agent = Reconciler(mock_runtime)
        context.artifacts["table_name"] = "d_y"
        context.artifacts["repo_path"] = str(tmp_path)
        recon_dir = tmp_path / "design" / "reconciliation"
        recon_dir.mkdir(parents=True)
        (recon_dir / "d_y.yaml").write_text("table: d_y\nassertions:\n  row_count_min: 1\n")

        lh_instance = MagicMock()
        lh_instance.get_row_count.return_value = 100
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="reconcile", context=context)

        assert result.output["spec_source"] == "repo"

    @pytest.mark.asyncio
    async def test_control_table_source_used_as_last_resort(self, mock_runtime, context, tmp_path):
        agent = Reconciler(mock_runtime)
        context.artifacts["table_name"] = "d_z"
        context.artifacts["repo_path"] = str(tmp_path)  # no spec in repo

        lh_instance = MagicMock()
        lh_instance.query.return_value = [
            {"spec_yaml": "table: d_z\nassertions:\n  row_count_min: 1\n"}
        ]
        lh_instance.get_row_count.return_value = 100
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="reconcile", context=context)

        assert result.output["spec_source"] == "control_table"

    @pytest.mark.asyncio
    async def test_no_spec_anywhere_skips_optional_reconciliation(self, mock_runtime, context, tmp_path):
        agent = Reconciler(mock_runtime)
        context.artifacts["table_name"] = "d_missing"
        context.artifacts["repo_path"] = str(tmp_path)

        lh_instance = MagicMock()
        lh_instance.query.return_value = []  # empty control table
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="reconcile", context=context)

        assert result.status == AgentStatus.COMPLETED
        assert result.output["skipped"] is True
        assert result.output["reason"] == "no_spec"
        assert "d_missing" in result.output["detail"]
        assert result.artifacts["reconciliation_report"]["skipped"] is True

    @pytest.mark.asyncio
    async def test_failed_assertions_propagate_to_agent_status(self, mock_runtime, context):
        agent = Reconciler(mock_runtime)
        context.artifacts["table_name"] = "t"
        context.artifacts["ticket_recon_yaml"] = (
            "table: t\nassertions:\n  row_count_min: 1000\n"
        )

        lh_instance = MagicMock()
        lh_instance.get_row_count.return_value = 0  # below the min
        with patch("data_platform_agents.build.tools.lakehouse_query.LakehouseQuery", return_value=lh_instance):
            result = await agent.execute(task="reconcile", context=context)

        assert result.status == AgentStatus.FAILED
        assert result.output["passed"] is False
        assert result.output["failed_count"] == 1
