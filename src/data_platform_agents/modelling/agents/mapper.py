"""Source-to-target mapper sub-agent (#56413).

Turns the logical model (from the Modeller #56412) into the source-to-target
mapping ``.md`` files the build suite's ``MappingParser`` consumes — the explicit
handoff from discovery+modelling to build. One mapping file per gold entity, in
the documented template shape (column lineage, keys, SCD, DQ rules).

Rendering is deterministic (see :mod:`..mapping`); this agent is the BaseAgent
workflow wrapper.
"""

from __future__ import annotations

from typing import Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ...discovery.schemas import RequirementsCatalog
from ..mapping import MappingFile, render_all
from ..schemas import LogicalModel


class SourceToTargetMapper(BaseAgent):
    """Renders the logical model into build-consumable mapping files."""

    name = "SourceToTargetMapper"
    description = (
        "Produces source-to-target mapping files (bronze/silver/gold) from the "
        "logical model + profiled source schemas: column lineage, transformations, "
        "natural/surrogate keys, SCD type, DQ rules. Output is the mapping .md the "
        "build agents' MappingParser consumes."
    )

    @property
    def system_prompt(self) -> str:
        return (
            "You are the Source-to-Target Mapping agent for a Fabric data-platform "
            "engagement. From the logical model and the profiled source schemas you "
            "produce the mapping documents the build pipeline consumes: for each "
            "target table, the column-level lineage from source to target, the "
            "natural and surrogate keys, the SCD type, and the data-quality rules. "
            "Every target column must trace to a real source column or a documented "
            "system rule — never invent lineage."
        )

    def _setup_tools(self) -> None:
        # Deterministic markdown rendering; no model-invoked tools.
        return None

    def render(
        self, model: LogicalModel, catalog: RequirementsCatalog
    ) -> list[MappingFile]:
        """Render every logical entity to a mapping file (deterministic)."""
        return render_all(model, catalog)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """BaseAgent entry point.

        Expects ``context.artifacts['logical_model']`` (LogicalModel, from the
        Modeller) and ``['catalog']`` (RequirementsCatalog).
        """
        model = context.artifacts.get("logical_model")
        catalog = context.artifacts.get("catalog")

        if not isinstance(model, LogicalModel) or not isinstance(
            catalog, RequirementsCatalog
        ):
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=(
                    "SourceToTargetMapper requires context.artifacts['logical_model'] "
                    "(LogicalModel) and ['catalog'] (RequirementsCatalog)."
                ),
            )

        mapping_files = self.render(model, catalog)
        self.log.info("mapping_files_rendered", count=len(mapping_files))

        output: dict[str, Any] = {
            "mapping_files": [
                {"path": mf.path, "entity_id": mf.entity_id} for mf in mapping_files
            ],
            "count": len(mapping_files),
        }
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
            artifacts={"mapping_files": mapping_files},
        )
