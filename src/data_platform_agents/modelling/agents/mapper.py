"""Source-to-target mapper sub-agent (#56413/#60449).

Turns the logical model into a typed MappingSpecPackage consumed directly by
build. Human-readable mapping documents are projections of that package.

The mapper authors the *transformation*, not just column lineage: it builds a
:class:`TransformationDesign` (silver consolidation + gold FK-resolution joins,
Kimball fact/dimension types, stage-by-stage pseudocode) and renders it into
silver + gold mapping docs. Design + rendering are deterministic (see
:mod:`..design`, :mod:`..mapping_spec_render`); this agent is the workflow wrapper.
"""

from __future__ import annotations

from typing import Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ...core.guards import StageStarvedError, require_inputs, require_outputs
from ...discovery.schemas import RequirementsCatalog
from ..capability import audit_design
from ..design import build_transformation_design, verify_design_against_schema
from ..judgement import (
    DEFAULT_MODEL,
    JOIN_SYSTEM_SUFFIX,
    LINEAGE_SYSTEM_SUFFIX,
    NATURAL_KEY_SYSTEM_SUFFIX,
    MAX_TOKENS,
    TEMPERATURE,
    parse_join_resolution,
    parse_lineage,
    parse_natural_key_resolution,
    render_join_prompt,
    render_lineage_prompt,
    render_natural_key_prompt,
)
from ..mapping import MappingFile, needs_lineage_resolution
from ..mapping_contract import build_mapping_specs
from ..mapping_decisions import apply_mapping_decisions
from ..mapping_spec_render import render_spec
from ..profiling import SourceProfileReport
from ..schemas import LogicalModel
from ..schemas.mapping_spec import MappingSpecPackage
from ..schemas.transform import TransformationDesign


class SourceToTargetMapper(BaseAgent):
    """Build the canonical mapping package and its human projections."""

    name = "SourceToTargetMapper"
    description = (
        "Produces a typed source-to-target package (silver/gold) from the "
        "logical model + profiled source schemas: column lineage, transformations, "
        "natural/surrogate keys, SCD type, and DQ rules. Build consumes the typed "
        "package; mapping Markdown is a human projection."
    )

    @property
    def system_prompt(self) -> str:
        return (
            "You are the Source-to-Target Mapping agent for a Fabric data-platform "
            "engagement. From the logical model and the profiled source schemas you "
            "produce the mapping contracts the build pipeline consumes: for each "
            "target table, the column-level lineage from source to target, the "
            "natural and surrogate keys, the SCD type, and the data-quality rules. "
            "Every target column must trace to a real source column or a documented "
            "system rule — never invent lineage."
        )

    def _setup_tools(self) -> None:
        # Deterministic package construction/rendering; no model-invoked tools.
        return None

    def build_design(
        self,
        model: LogicalModel,
        catalog: RequirementsCatalog,
        profiles: SourceProfileReport | list[SourceProfileReport] | None = None,
    ) -> tuple[TransformationDesign, dict[str, list[str]]]:
        """Build the transformation design and verify its inferred keys.

        Deterministic: builds the design, then confirms every ``inferred`` join /
        FK key against the profiled schema (:func:`..design.verify_design_against_schema`).
        Returns the (verified) design and the ``{"verified", "unresolved"}`` report.
        """
        design = build_transformation_design(catalog, model, profiles)
        return verify_design_against_schema(design, profiles)

    def render(
        self,
        model: LogicalModel,
        catalog: RequirementsCatalog,
        profiles: SourceProfileReport | list[SourceProfileReport] | None = None,
        overrides: dict[str, dict[str, str]] | None = None,
    ) -> list[MappingFile]:
        """Build (+verify) the design and render it to silver + gold docs."""
        design, _ = self.build_design(model, catalog, profiles)
        semantic = build_semantic_model(catalog, model, design)
        return render_design(model, catalog, design, semantic, overrides)

    async def resolve_design_joins(
        self,
        design: TransformationDesign,
        profiles: SourceProfileReport | list[SourceProfileReport] | None,
    ) -> TransformationDesign:
        """Judgement overlay: resolve the FK join keys the schema check couldn't.

        For each gold fact still carrying an ``inferred`` FK resolution, ask the
        model to map it to a real profiled source column (e.g. a date dimension →
        the ``order_datetime`` column). The pick is code-validated to be a genuine
        profiled column (:func:`..judgement.parse_join_resolution`) — the model
        maps, never invents. Degrades to the unchanged design on any model error
        or when there are no profiles to match against.
        """
        reports = (
            [profiles] if isinstance(profiles, SourceProfileReport)
            else list(profiles or [])
        )
        candidates: list[tuple[str, str]] = [
            (col.name, col.data_type)
            for report in reports for table in report.tables for col in table.columns
        ]
        if not candidates:
            return design
        valid = {name for name, _ in candidates}
        config = self.runtime.get_agent_config(self.name.lower())

        new_gold = []
        for gold in design.gold:
            unresolved = [fk for fk in gold.fk_resolutions if fk.inferred]
            if not unresolved:
                new_gold.append(gold)
                continue
            messages = [
                {"role": "system", "content": self.system_prompt + JOIN_SYSTEM_SUFFIX},
                {"role": "user", "content": render_join_prompt(
                    gold.entity_id,
                    [(fk.fk_column, fk.dimension) for fk in unresolved],
                    candidates,
                )},
            ]
            try:
                resp = await self.runtime.call_model(
                    messages=messages,
                    model=config.get("model", DEFAULT_MODEL),
                    temperature=config.get("temperature", TEMPERATURE),
                    max_tokens=config.get("max_tokens", MAX_TOKENS),
                    agent=self.name,
                )
            except Exception as exc:  # noqa: BLE001 — judgement must never break mapping
                self.log.warning("join_resolve_skipped", entity=gold.entity_id, error=str(exc))
                new_gold.append(gold)
                continue
            picks = parse_join_resolution(resp.get("content") or "", valid)
            new_fks = [
                fk.model_copy(update={"fact_key": picks[fk.fk_column], "inferred": False})
                if fk.inferred and fk.fk_column in picks else fk
                for fk in gold.fk_resolutions
            ]
            new_gold.append(gold.model_copy(update={"fk_resolutions": new_fks}))
        resolved = sum(
            1 for g in new_gold for fk in g.fk_resolutions if not fk.inferred
        ) - sum(1 for g in design.gold for fk in g.fk_resolutions if not fk.inferred)
        self.log.info("design_joins_resolved", newly_resolved=resolved)
        return design.model_copy(update={"gold": new_gold})

    async def resolve_natural_keys(
        self, catalog: RequirementsCatalog,
        profiles: SourceProfileReport | list[SourceProfileReport] | None,
    ) -> tuple[RequirementsCatalog, int]:
        """Resolve invalid silver natural keys with schema-proven unique picks."""
        reports = ([profiles] if isinstance(profiles, SourceProfileReport)
                   else list(profiles or []))
        by_system = {report.system_name.casefold(): report for report in reports}
        sources = {source.id: source for source in catalog.sources}
        updated = catalog.model_copy(deep=True)
        config = self.runtime.get_agent_config(self.name.lower())
        resolved = 0
        for entity in updated.silver_entities:
            source = sources.get(entity.sources[0]) if entity.sources else None
            system = source.source_system if source else None
            report = by_system.get((system or "").casefold())
            if report is None:
                continue
            columns = [column for table in report.tables for column in table.columns]
            valid = {column.name for column in columns}
            if entity.business_key and all(key in valid for key in entity.business_key):
                continue
            candidates = [
                (column.name, column.data_type, column.total,
                 column.distinct_count, column.null_count)
                for column in columns
                if column.total > 0 and column.distinct_count == column.total
                and column.null_count == 0
            ]
            if not candidates:
                continue
            try:
                response = await self.runtime.call_model(
                    messages=[
                        {"role": "system", "content": self.system_prompt + NATURAL_KEY_SYSTEM_SUFFIX},
                        {"role": "user", "content": render_natural_key_prompt(entity.name, candidates)},
                    ],
                    model=config.get("model", DEFAULT_MODEL), temperature=TEMPERATURE,
                    max_tokens=MAX_TOKENS, agent=self.name,
                )
            except Exception as exc:  # judgement failure leaves the hard gate closed
                self.log.warning("natural_key_resolve_skipped", entity=entity.name,
                                 error=str(exc))
                continue
            pick = parse_natural_key_resolution(
                response.get("content") or "", {candidate[0] for candidate in candidates})
            if pick:
                entity.business_key = [pick]
                resolved += 1
        return updated, resolved

    async def resolve_lineage(
        self,
        model: LogicalModel,
        profiles: SourceProfileReport | list[SourceProfileReport] | None,
    ) -> dict[str, dict[str, str]]:
        """Judgement overlay: resolve ambiguous column lineage against the schema.

        For each entity, the columns whose source field the renderer could only
        guess (see :func:`..mapping.needs_lineage_resolution`) are matched to a
        real profiled source column by the model. The pick is code-validated to
        be a genuine candidate (:func:`..judgement.parse_lineage`) — judgement
        can refine an ambiguous guess, never invent lineage. Degrades to ``{}``
        (deterministic rendering) per-entity on any model error, and skips
        entirely when there are no profiled schemas to match against.
        """
        reports = (
            [profiles]
            if isinstance(profiles, SourceProfileReport)
            else list(profiles or [])
        )
        candidates: list[tuple[str, str]] = [
            (col.name, col.data_type)
            for report in reports
            for table in report.tables
            for col in table.columns
        ]
        if not candidates:
            return {}
        valid = {name for name, _ in candidates}

        config = self.runtime.get_agent_config(self.name.lower())
        overrides: dict[str, dict[str, str]] = {}
        for entity in model.entities:
            ambiguous = [c for c in entity.columns if needs_lineage_resolution(c)]
            if not ambiguous:
                continue
            messages = [
                {"role": "system", "content": self.system_prompt + LINEAGE_SYSTEM_SUFFIX},
                {
                    "role": "user",
                    "content": render_lineage_prompt(entity.id, ambiguous, candidates),
                },
            ]
            try:
                resp = await self.runtime.call_model(
                    messages=messages,
                    model=config.get("model", DEFAULT_MODEL),
                    temperature=config.get("temperature", TEMPERATURE),
                    max_tokens=config.get("max_tokens", MAX_TOKENS),
                    agent=self.name,
                )
            except Exception as exc:  # noqa: BLE001 — judgement must never break mapping
                self.log.warning("lineage_skipped", entity=entity.id, error=str(exc))
                continue
            resolved = parse_lineage(resp.get("content") or "", valid)
            if resolved:
                overrides[entity.id] = resolved
        self.log.info("lineage_resolved", entities=len(overrides))
        return overrides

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

        try:
            require_inputs(
                self.name,
                allow_empty=bool(context.metadata.get("allow_empty")),
                model_entities=len(model.entities),
            )
        except StageStarvedError as exc:
            self.log.error("stage_starved", error=str(exc))
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                               error=str(exc))

        profiles = context.artifacts.get("profiles")
        if profiles is None:
            profiles = context.artifacts.get("profile_report")

        natural_keys_resolved = 0
        if context.metadata.get("resolve_lineage"):
            catalog, natural_keys_resolved = await self.resolve_natural_keys(catalog, profiles)

        # Build the design and verify its inferred keys against the profiled
        # schema (deterministic — always runs).
        design, verify_report = self.build_design(model, catalog, profiles)

        overrides: dict[str, dict[str, str]] | None = None
        if context.metadata.get("resolve_lineage"):
            overrides = await self.resolve_lineage(model, profiles)
            # Judgement overlay for the FK joins the schema check couldn't confirm.
            design = await self.resolve_design_joins(design, profiles)

        mapping_specs = build_mapping_specs(
            model, catalog, design, profiles, overrides
        )
        mapping_specs = apply_mapping_decisions(
            mapping_specs, context.artifacts.get("mapping_decisions"), catalog
        )
        mapping_package = MappingSpecPackage(specs=mapping_specs)
        mapping_files = [
            MappingFile(
                path=rendered.path,
                content=rendered.content,
                entity_id=spec.target_id.rsplit(".", 1)[-1],
            )
            for spec in mapping_package.specs
            for rendered in [render_spec(spec)]
        ]

        try:
            require_outputs(
                self.name,
                allow_empty=bool(context.metadata.get("allow_empty")),
                mapping_files=len(mapping_files),
            )
        except StageStarvedError as exc:
            self.log.error("stage_starved", error=str(exc))
            return AgentResult(agent_name=self.name, status=AgentStatus.FAILED,
                               error=str(exc))

        unresolved_after = sum(
            fk.inferred for g in design.gold for fk in g.fk_resolutions
        ) + sum(e.inferred for g in design.gold for e in g.join_graph)
        unresolved_natural_keys = sum(
            "natural key" in item for item in verify_report["unresolved"]
        )
        unresolved_after += unresolved_natural_keys

        # Capability audit (B3 / #58355): a stage kind the engine cannot realise
        # is surfaced in the emitted doc (see render_design) AND reported here so
        # the run report shows it. The mapper does not raise — an unsupported
        # construct is marked, not fatal, at the design stage; the build-side
        # PipelineValidator is the gate that hard-rejects it before Loop A.
        unsupported = audit_design(design)
        self.log.info(
            "mapping_files_rendered",
            count=len(mapping_files),
            keys_verified=len(verify_report["verified"]),
            keys_unresolved=unresolved_after,
            unsupported_stages=len(unsupported),
        )
        if unsupported:
            self.log.warning(
                "design_has_unsupported_constructs",
                constructs=[f"{u.entity}.{u.stage}:{u.kind}" for u in unsupported],
            )

        output: dict[str, Any] = {
            "mapping_files": [
                {"path": mf.path, "entity_id": mf.entity_id} for mf in mapping_files
            ],
            "count": len(mapping_files),
            "mapping_specs": len(mapping_specs),
            "keys_verified": len(verify_report["verified"]),
            "keys_unresolved": unresolved_after,
            "natural_keys_unresolved": unresolved_natural_keys,
            "natural_keys_resolved": natural_keys_resolved,
            "unsupported_constructs": [
                {"entity": u.entity, "stage": u.stage, "kind": u.kind, "reason": str(u.error)}
                for u in unsupported
            ],
        }
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
            artifacts={
                "mapping_files": mapping_files,
                "mapping_package": mapping_package,
                # Temporary compatibility surface; build must use mapping_package.
                "mapping_specs": mapping_specs,
                "design": design,
                "unsupported_constructs": unsupported,
            },
        )
