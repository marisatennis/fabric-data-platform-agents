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


def _extract_error_detail(payload: Any) -> str | None:
    """Find a cell/driver traceback inside Fabric's nested run output."""
    candidates: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            lowered = value.lower()
            if any(
                marker in lowered for marker in ("traceback", "exception", "analysiserror", "spark")
            ):
                candidates.append(value)
        elif isinstance(value, dict):
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)

    walk(payload)
    return max(candidates, key=len)[:8000] if candidates else None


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

        # Git-synchronised notebook metadata contains IDs from its source
        # workspace. Bind the target layer's runtime resources explicitly so a
        # fresh stack never executes against stale or placeholder IDs.
        lakehouses = await client.list_items(workspace_id=ws_id, item_type="Lakehouse")
        default_lakehouse = (
            {"name": lakehouses[0].name, "id": lakehouses[0].id, "workspaceId": ws_id}
            if lakehouses
            else None
        )
        environments = await client.list_items(workspace_id=ws_id, item_type="Environment")
        environment_item = next(
            (item for item in environments if item.name == f"{layer}-env"),
            environments[0] if environments else None,
        )
        environment = (
            {"id": environment_item.id, "workspaceId": ws_id} if environment_item else None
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
        error_detail = _extract_error_detail(result.output)
        if not success and not error_detail:
            try:
                error_detail = _extract_error_detail(
                    await client.get_notebook_output(result.run_id)
                )
            except Exception as exc:
                self.log.info(
                    "notebook_error_detail_unavailable",
                    run_id=result.run_id,
                    error=str(exc),
                )
        out = {
            "run_id": result.run_id,
            "load_id": load_id,
            "layer": layer,
            "status": result.status.value,
            "duration_seconds": result.duration_seconds,
            "error_message": result.error_message,
            "error_detail": error_detail,
        }
        self.log.info("execution_complete", success=success, **out)
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED if success else AgentStatus.FAILED,
            output=out,
            error=None if success else result.error_message,
            # Surface load_id / run_id at the top level too — the Observer reads
            # context.artifacts['load_id'] directly, not the nested {layer}_run.
            artifacts={
                f"{layer}_run": out,
                "load_id": load_id,
                "run_id": result.run_id,
                **({"stack_trace": error_detail} if error_detail else {}),
            },
        )
