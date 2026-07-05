"""Conceptual & logical modeller sub-agent (#56412).

Turns the approved requirements (dimensions, facts, metrics, silver entities)
into the physical-layer-independent :class:`LogicalModel` — surrogate/natural
keys, SCD intent, foreign keys + relationships to conformed dimensions, measures,
and watermark — reconciled against the profiled source schemas produced by
:class:`SourceProfiler` (#56411). The logical model is the mapper's (#56413)
input.

The structural derivation is deterministic (see :mod:`..logical`); this agent is
the BaseAgent workflow wrapper.
"""

from __future__ import annotations

from typing import Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ...discovery.schemas import RequirementsCatalog
from ..logical import build_logical_model
from ..profiling import SourceProfileReport
from ..schemas import LogicalModel


class Modeller(BaseAgent):
    """Builds the logical model from the approved requirements + profiled schemas."""

    name = "Modeller"
    description = (
        "Turns the approved requirements (dimensions, facts, metrics) into the "
        "conceptual and logical model — conformed dimensions, facts, keys, and "
        "SCD intent — reconciled against profiled source schemas. Physical-layer "
        "independent; the input to the source-to-target mapper."
    )

    @property
    def system_prompt(self) -> str:
        return (
            "You are the Data Modelling agent for a Fabric data-platform "
            "engagement. From the approved requirements — use cases, the "
            "fact×dimension×metric matrix, and conformed dimensions — you produce "
            "a conceptual model (entities, relationships, business grain) and then "
            "a logical model (conformed dimensions, facts, surrogate/natural keys, "
            "SCD intent). The model is physical-layer independent and must "
            "reconcile with the real profiled source schemas: never invent a "
            "column the source cannot supply."
        )

    def _setup_tools(self) -> None:
        # Structural modelling is deterministic; no model-invoked tools.
        return None

    def build_model(
        self,
        catalog: RequirementsCatalog,
        profiles: SourceProfileReport | list[SourceProfileReport] | None = None,
    ) -> LogicalModel:
        """Build the logical model (deterministic)."""
        return build_logical_model(catalog, profiles)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """BaseAgent entry point.

        Expects ``context.artifacts['catalog']`` (RequirementsCatalog). Optional
        profiled schemas via ``['profiles']`` (a report or list) or the single
        ``['profile_report']`` an upstream SourceProfiler leaves behind.
        """
        catalog = context.artifacts.get("catalog")
        if not isinstance(catalog, RequirementsCatalog):
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="Modeller requires context.artifacts['catalog'] (RequirementsCatalog).",
            )

        profiles = context.artifacts.get("profiles")
        if profiles is None:
            profiles = context.artifacts.get("profile_report")

        model = self.build_model(catalog, profiles)
        self.log.info(
            "logical_model_built",
            entities=len(model.entities),
            dimensions=len(model.dimensions),
            facts=len(model.facts),
            relationships=len(model.relationships),
        )

        output: dict[str, Any] = {
            "entities": [e.id for e in model.entities],
            "dimensions": [e.id for e in model.dimensions],
            "facts": [e.id for e in model.facts],
            "relationships": len(model.relationships),
        }
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
            artifacts={"logical_model": model},
        )
