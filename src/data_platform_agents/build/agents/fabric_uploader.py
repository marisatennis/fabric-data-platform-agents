"""FabricUploader - pushes YAML configs and (optionally) notebooks into Fabric.

For a typical new-table workflow it only needs to upload one YAML file into
the silver or gold lakehouse Files/inputs/ area. Notebook + lakehouse items
are usually shared across tickets and are already present in the workspace.

This agent is deterministic -- it does not call the LLM.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent

if TYPE_CHECKING:
    from ...core.runtime import AgentRuntime


class FabricUploader(BaseAgent):
    """Uploads generated YAMLs (and optionally notebooks) into a Fabric workspace."""

    name = "FabricUploader"
    description = "Uploads generated YAML configs and Fabric items into a leased workspace pool."

    @property
    def system_prompt(self) -> str:
        return (
            "You are the FabricUploader. You push generated YAML configs and, "
            "where required, notebook/lakehouse item definitions into a leased "
            "agent workspace pool. You do not modify YAMLs and you do not "
            "interpret results."
        )

    def _setup_tools(self) -> None:
        return  # deterministic; no LLM tool registration

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Upload YAMLs (and any new items) to the leased pool.

        Expects in context.artifacts:
          - ``workspace_pool``      -- from WorkspacePoolManager.lease (required)
          - ``yaml_uploads``        -- list of dicts: {local_path, layer, remote_path}
                                       layer in {"silver", "gold"}; remote_path is
                                       relative to Files/ (e.g. "inputs/silver/customer.yaml")
          - ``item_uploads``        -- list of dicts: {local_dir, layer, item_type}
                                       optional; pushes notebooks / lakehouses

        Returns ``output={"yamls_uploaded": N, "items_uploaded": M}``.
        """
        pool = context.artifacts.get("workspace_pool")
        if not pool:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="Missing context.artifacts['workspace_pool'] (lease one first)",
            )

        from ..tools.fabric_tools import FabricClient

        client = FabricClient()

        yaml_uploads = list(context.artifacts.get("yaml_uploads", []))
        item_uploads = context.artifacts.get("item_uploads", [])

        # If the workflow didn't pre-build yaml_uploads but a YAML was generated
        # in-memory (yaml_config), materialise it to a temp file and queue the
        # upload to inputs/{layer}/{schema}/{table}.yaml. Without this the
        # uploader was a silent no-op and the orchestrator never saw the new
        # config, so the table was never built (false success).
        if not yaml_uploads and context.artifacts.get("yaml_config"):
            import tempfile

            yaml_config = context.artifacts["yaml_config"]
            table_name = context.artifacts.get("table_name")
            layer = context.artifacts.get("layer")
            if not table_name or not layer:
                return AgentResult(
                    agent_name=self.name,
                    status=AgentStatus.FAILED,
                    error="yaml_config present but table_name/layer missing for upload",
                )
            schema = "dimension"
            for line in yaml_config.splitlines():
                if line.strip().startswith("target_schema:"):
                    schema = line.split(":", 1)[1].strip().strip("\"'") or schema
                    break
            else:
                if table_name.startswith("f_"):
                    schema = "fact"

            tmp = Path(tempfile.gettempdir()) / f"{table_name}.yaml"
            tmp.write_text(yaml_config)
            yaml_uploads = [
                {
                    "local_path": str(tmp),
                    "layer": layer,
                    "remote_path": f"inputs/{layer}/{schema}/{table_name}.yaml",
                }
            ]
            self.log.info("yaml_upload_synthesised", remote_path=yaml_uploads[0]["remote_path"])

        # YAMLs go into the lakehouse Files/ area of the targeted layer
        for spec in yaml_uploads:
            ws_id = pool[f"{spec['layer']}_ws_id"]
            # Each layer has a single lakehouse named after the layer
            ws_items = await client.list_items(workspace_id=ws_id, item_type="Lakehouse")
            target_lh = next((it for it in ws_items if it.name == spec["layer"]), None)
            if target_lh is None:
                return AgentResult(
                    agent_name=self.name,
                    status=AgentStatus.FAILED,
                    error=f"Lakehouse '{spec['layer']}' not found in workspace {ws_id}",
                )
            await client.upload_to_lakehouse_files(
                local_path=Path(spec["local_path"]),
                remote_path=spec["remote_path"],
                lakehouse_id=target_lh.id,
                workspace_id=ws_id,
            )

        # Fabric items (notebooks, lakehouses, semantic models) -- only if asked
        for spec in item_uploads:
            ws_id = pool[f"{spec['layer']}_ws_id"]
            await client.upsert_item(
                item_dir=Path(spec["local_dir"]),
                item_type=spec["item_type"],
                workspace_id=ws_id,
            )

        output = {
            "yamls_uploaded": len(yaml_uploads),
            "items_uploaded": len(item_uploads),
        }
        self.log.info("upload_complete", **output)
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
        )
