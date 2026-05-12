"""FabricUploader - pushes YAML configs and (optionally) notebooks into Fabric.

For a typical new-table workflow it only needs to upload one YAML file into
the silver or gold lakehouse Files/inputs/ area. Notebook + lakehouse items
are usually shared across tickets and are already present in the workspace.

This agent is deterministic -- it does not call the LLM.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ..core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent

if TYPE_CHECKING:
    from ..core.runtime import AgentRuntime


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

        yaml_uploads = context.artifacts.get("yaml_uploads", [])
        item_uploads = context.artifacts.get("item_uploads", [])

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
