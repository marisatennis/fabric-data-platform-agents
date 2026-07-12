"""Executor - runs silver/gold orchestrator notebooks and waits for completion.

The agent triggers a Fabric notebook by name (silver-orchestrator or
gold-orchestrator), passes parameters describing which YAMLs to run, polls
for completion, and surfaces the load_id + status. The Observer reads logs
afterwards.

This agent is deterministic -- it does not call the LLM.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class Executor(BaseAgent):
    """Runs the silver or gold orchestrator notebook and waits for completion."""

    name = "Executor"
    description = "Triggers the layer orchestrator notebook in Fabric and waits for completion."

    @property
    def system_prompt(self) -> str:
        return (
            "You are the Executor. You trigger the layer orchestrator notebook "
            "(silver-orchestrator or gold-orchestrator) in the leased agent "
            "workspace, pass parameters that scope the run to the YAMLs the "
            "FabricUploader just uploaded, and wait for it to complete. You do "
            "not interpret results."
        )

    def _setup_tools(self) -> None:
        return  # deterministic

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Run a layer orchestrator and wait for it to finish.

        Expects in context.artifacts:
          - ``workspace_pool``    -- from WorkspacePoolManager.lease (required)
          - ``layer``             -- "silver" | "gold" (required)
          - ``run_files``         -- list of YAML filenames to run (optional;
                                     empty list = run the whole layer)
          - ``run_schedule``      -- "daily" | "weekly" | "monthly" | "all"
                                     (defaults to "all")
          - ``full_load``         -- bool, defaults to False
          - ``timeout_seconds``   -- defaults to 1800

        Returns output with ``run_id``, ``load_id``, ``status``, ``duration_seconds``.
        """
        pool = context.artifacts.get("workspace_pool")
        layer = context.artifacts.get("layer")
        if not pool or layer not in ("silver", "gold"):
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="Missing workspace_pool or invalid layer; expected layer in {silver, gold}",
            )

        from ..tools.fabric_tools import FabricClient, NotebookRunStatus

        client = FabricClient()
        ws_id = pool[f"{layer}_ws_id"]
        table_name = context.artifacts.get("table_name")

        # Build ONE table by calling the per-table template directly (the same
        # notebook the orchestrator invokes per table, with a FILE_PATH param).
        # This avoids a whole-layer orchestrator run — a sibling table's failure
        # can't fail this build, and there's no run_files string-scoping issue.
        items = await client.list_items(workspace_id=ws_id, item_type="Notebook")
        notebook_name = f"{layer}-template"
        notebook = next((it for it in items if it.name == notebook_name), None)
        if notebook is None:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=f"Notebook '{notebook_name}' not found in workspace {ws_id}",
            )

        # Bind the layer's lakehouse explicitly. Git-synced notebooks carry
        # placeholder lakehouse/workspace ids in their committed metadata, so
        # without this binding the run fails with "LakehouseWorkspaceId is not
        # a valid GUID: 00000000-...".
        lakehouses = await client.list_items(workspace_id=ws_id, item_type="Lakehouse")
        default_lakehouse = (
            {"name": lakehouses[0].name, "id": lakehouses[0].id, "workspaceId": ws_id}
            if lakehouses
            else None
        )
        # Bind the layer's published environment for the same reason — the
        # committed metadata's environmentId belongs to the origin workspace,
        # so without this the session runs on the bare default env and the
        # DeltaGen engine's dependencies (pydantic, pyyaml) are missing.
        envs = await client.list_items(workspace_id=ws_id, item_type="Environment")
        env_item = next((e for e in envs if e.name == f"{layer}-env"),
                        envs[0] if envs else None)
        environment = (
            {"id": env_item.id, "workspaceId": ws_id} if env_item else None
        )

        # Derive the schema (dimension/fact) for the FILE_PATH from the YAML.
        yaml_config = context.artifacts.get("yaml_config", "") or ""
        schema = "dimension"
        for line in yaml_config.splitlines():
            if line.strip().startswith("target_schema:"):
                schema = line.split(":", 1)[1].strip().strip("\"'") or schema
                break
        else:
            if (table_name or "").startswith("f_"):
                schema = "fact"

        file_path = f"/lakehouse/default/Files/inputs/{layer}/{schema}/{table_name}.yaml"

        load_id = str(uuid.uuid4())
        parameters: dict[str, Any] = {
            "FILE_PATH": file_path,
            "FULL_LOAD": bool(context.artifacts.get("full_load", True)),
            "DEBUG": False,
            "RUN_ID": load_id,
        }
        timeout = int(context.artifacts.get("timeout_seconds", 1800))
        self.log.info("running_template", notebook=notebook_name, file_path=file_path)

        result = await client.execute_notebook(
            notebook_id=notebook.id,
            parameters=parameters,
            timeout_seconds=timeout,
            default_lakehouse=default_lakehouse,
            environment=environment,
        )

        success = result.status == NotebookRunStatus.COMPLETED
        out = {
            "run_id": result.run_id,
            "load_id": load_id,
            "layer": layer,
            "status": result.status.value,
            "duration_seconds": result.duration_seconds,
            "error_message": result.error_message,
        }
        self.log.info("execution_complete", success=success, **out)
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED if success else AgentStatus.FAILED,
            output=out,
            error=None if success else result.error_message,
            # Surface load_id / run_id at the top level too — the Observer reads
            # context.artifacts['load_id'] directly, not the nested {layer}_run.
            artifacts={f"{layer}_run": out, "load_id": load_id, "run_id": result.run_id},
        )
