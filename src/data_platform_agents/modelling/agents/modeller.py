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

from ...core.guards import StageStarvedError, require_inputs, require_outputs
from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ...discovery.schemas import RequirementsCatalog
from ..judgement import (
    DEFAULT_MODEL,
    MAX_TOKENS,
    TEMPERATURE,
    TYPE_SYSTEM_SUFFIX,
    apply_types,
    parse_types,
    render_type_prompt,
    string_default_columns,
)
from ..derivation import derive_structural_model
from ..logical import build_logical_model
from ..profiling import SourceProfileReport
from ..schemas import LogicalModel
from ..schemas.rationale import ModelRationale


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

    def derive_structure(
        self, catalog: RequirementsCatalog
    ) -> tuple[RequirementsCatalog, ModelRationale]:
        """Decide the facts and conformed dimensions from the requirements (M1).

        This is the modelling *reasoning* the agent used to skip. When discovery
        hands over requirements (metrics + stories) without a pre-decided star
        schema, the Modeller groups metrics by measurement grain into facts,
        derives the dimensions each needs, and conforms dimensions shared across
        facts — recording *why* at each step (see ``derivation`` and
        ``schemas.rationale``). Returns a catalogue augmented with the derived
        facts/dimensions (so ``build_logical_model`` can consume it unchanged)
        and the rationale to carry to the deliverable.
        """
        derived = derive_structural_model(catalog)
        augmented = catalog.model_copy(update={
            "facts": derived.facts, "dimensions": derived.dimensions})
        return augmented, derived.rationale

    async def refine_types(self, model: LogicalModel) -> LogicalModel:
        """Judgement overlay: sharpen ``string``-defaulted column types.

        The deterministic builder types a generic/unrecognised source column as
        ``string``. This pass asks the model to infer a more specific logical
        type from the column name — constrained to the allowed vocabulary and to
        non-key string-defaulted columns only (see :func:`..judgement.apply_types`).
        Degrades to the deterministic model on any error, and skips entities with
        nothing to refine.
        """
        candidates = string_default_columns(model)
        if not candidates:
            return model
        config = self.runtime.get_agent_config(self.name.lower())
        refined: dict[str, dict[str, str]] = {}
        for entity_id, cols in candidates.items():
            messages = [
                {"role": "system", "content": self.system_prompt + TYPE_SYSTEM_SUFFIX},
                {"role": "user", "content": render_type_prompt(entity_id, cols)},
            ]
            try:
                resp = await self.runtime.call_model(
                    messages=messages,
                    model=config.get("model", DEFAULT_MODEL),
                    temperature=config.get("temperature", TEMPERATURE),
                    max_tokens=config.get("max_tokens", MAX_TOKENS),
                    agent=self.name,
                )
            except Exception as exc:  # noqa: BLE001 — judgement must never break modelling
                self.log.warning("type_refine_skipped", entity=entity_id, error=str(exc))
                continue
            types = parse_types(resp.get("content") or "")
            if types:
                refined[entity_id] = types
        model = apply_types(model, refined)
        self.log.info("types_refined", entities=len(refined))
        return model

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

        # M1: decide the structure from requirements when discovery didn't hand
        # over a pre-built star schema. Auto when there are no facts to
        # transcribe; forceable via metadata for the split where discovery no
        # longer emits structure at all. This runs BEFORE the starvation gate
        # (#58346) so derived facts count as modellable input — a
        # requirements-only catalogue is a valid Modeller input post-M1, not a
        # starved one.
        rationale: ModelRationale | None = None
        if context.metadata.get("derive_structure") or not catalog.facts:
            catalog, rationale = self.derive_structure(catalog)
            self.log.info("structure_derived", facts=len(catalog.facts),
                          dimensions=len(catalog.dimensions),
                          inferred=rationale.inferred_count)

        # Starvation gate (#58346): the Modeller is starved only when it has
        # nothing to model. Deliberately NOT gated on `sources` — profiling is a
        # separate, optional input (``build_model`` handles no profiles), so a
        # sources-less catalogue with facts/metrics is modellable, not starved.
        try:
            require_inputs(
                self.name,
                allow_empty=bool(context.metadata.get("allow_empty")),
                modellable_items=(len(catalog.facts) + len(catalog.dimensions)
                                  + len(catalog.silver_entities)),
            )
        except StageStarvedError as exc:
            self.log.error("stage_starved", error=str(exc))
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                               error=str(exc))

        model = self.build_model(catalog, profiles)

        try:
            require_outputs(
                self.name,
                allow_empty=bool(context.metadata.get("allow_empty")),
                entities=len(model.entities),
            )
        except StageStarvedError as exc:
            self.log.error("stage_starved", error=str(exc))
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                               error=str(exc))

        if context.metadata.get("refine_types"):
            model = await self.refine_types(model)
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
        if rationale is not None:
            output["derived_facts"] = len(rationale.facts)
            output["inferred_decisions"] = rationale.inferred_count
        artifacts: dict[str, Any] = {"logical_model": model}
        if rationale is not None:
            artifacts["model_rationale"] = rationale
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
            artifacts=artifacts,
        )
