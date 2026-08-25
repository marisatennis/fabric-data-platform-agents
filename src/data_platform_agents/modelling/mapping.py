"""Source-to-target mapping-file rendering (#56413).

Renders the logical model's gold entities (dimensions, facts) into the mapping
``.md`` files the build suite's ``MappingParser`` consumes — the explicit
handoff from discovery+modelling to build. Follows the structure of
``docs/mapping_templates/silver.md`` (title, target identifier, load mode, the
Field Mapping pipe table, DQ rules), adapted to the gold target identifier.

Deterministic string rendering from the :class:`LogicalModel` — no LLM. Source
lineage for each target field is derived from the logical column's role
(surrogate/natural/FK/scd2/watermark/measure) and, for descriptive attributes,
from the ``From <table>.<col>`` provenance the modeller recorded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..core.capabilities import EngineCapabilities, load_capabilities
from ..discovery.schemas import RequirementsCatalog
from .capability import UnsupportedConstruct, audit_stage_chain
from .schemas import LogicalColumn, LogicalEntity, LogicalModel
from .schemas.semantic import SemanticModel
from .schemas.transform import GoldDesign, SilverDesign, TransformationDesign

_FROM_RE = re.compile(r"From\s+(?P<table>\w+)\.(?P<col>\w+)")


@dataclass
class MappingFile:
    """A rendered mapping doc: where it should live + its markdown content."""

    path: str
    content: str
    entity_id: str


def _silver_source_name(
    entity: LogicalEntity, catalog: RequirementsCatalog
) -> str:
    """Best-effort silver source table name for a gold entity."""
    se_id = entity.source_silver_entity
    if se_id:
        se = next((s for s in catalog.silver_entities if s.id == se_id), None)
        if se is not None:
            return se.name
    return entity.id.removeprefix("d_").removeprefix("f_")


def _business_key(entity: LogicalEntity, catalog: RequirementsCatalog) -> list[str]:
    se_id = entity.source_silver_entity
    if se_id:
        se = next((s for s in catalog.silver_entities if s.id == se_id), None)
        if se is not None:
            return se.business_key
    return []


def needs_lineage_resolution(col: LogicalColumn) -> bool:
    """True when the source field for ``col`` is only a name-guess.

    A plain descriptive column with no key role and no recorded
    ``From <table>.<col>`` provenance falls back to ``col.name.lower()`` — the
    renderer assumes target name == source name. Those are the columns the
    judgement layer (:mod:`.judgement`) can resolve against the profiled schema.
    """
    if col.key is not None:
        return False
    return _FROM_RE.search(col.description or "") is None


def _source_field(
    col: LogicalColumn,
    business_key: list[str],
    overrides: dict[str, str] | None = None,
) -> str:
    """Derive the source expression/field for one target column.

    ``overrides`` (target-column-name → source-field), when supplied by the
    judgement layer, replaces the name-guess fallback only — key roles and
    recorded provenance always win, so judgement can never override a fact.
    """
    if col.key == "surrogate":
        return "(generated surrogate)"
    if col.key == "natural":
        return ", ".join(business_key) if business_key else "(natural key)"
    if col.key == "foreign":
        return f"(lookup {col.references})" if col.references else "(lookup)"
    if col.key == "scd2":
        return "(SCD2 system column)"
    if col.key == "watermark":
        return "(source watermark)"
    match = _FROM_RE.search(col.description or "")
    if match:
        return match.group("col")
    if overrides and col.name in overrides:
        return overrides[col.name]
    return col.name.lower()


def _field_row(
    col: LogicalColumn,
    source_system: str,
    source_table: str,
    business_key: list[str],
    overrides: dict[str, str] | None = None,
) -> str:
    natural = "Yes" if col.key == "natural" else "No"
    is_null = "Yes" if col.nullable else "No"
    default = "" if col.nullable else ("Unknown" if col.data_type == "string" else "")
    partition = "Yes" if col.key == "watermark" else "No"
    notes = col.description or ("Measure" if col.measure else "")
    if col.dq_flag:
        notes = f"{notes} (see {col.dq_flag})".strip()
    return (
        f"| {source_system} | {source_table} | "
        f"{_source_field(col, business_key, overrides)} "
        f"| {col.name} | {natural} | {col.data_type.upper()} | {is_null} "
        f"| {default} | {partition} | {notes} |"
    )


def render_mapping(
    entity: LogicalEntity,
    catalog: RequirementsCatalog,
    overrides: dict[str, str] | None = None,
) -> MappingFile:
    """Render one gold entity to a mapping ``.md``.

    ``overrides`` (target-column-name → resolved source field) comes from the
    optional lineage-disambiguation judgement pass; ``None`` renders the
    deterministic default.
    """
    target_schema = "dimension" if entity.kind == "dimension" else "fact"
    target_id = f"gold.{target_schema}.{entity.id}"
    silver_name = _silver_source_name(entity, catalog)
    source_system = silver_name
    source_table = f"silver.{silver_name}"
    business_key = _business_key(entity, catalog)

    watermark = next((c.name for c in entity.columns if c.key == "watermark"), None)
    load_mode = (
        f"- Incremental --> [{watermark}]" if watermark else "- Full"
    )

    header = [
        f"## Document Title: [{source_system} {entity.id} Mapping]",
        "",
        "## gold layer table",
        "",
        f"### Gold {target_schema} table containing {entity.grain}.",
        "",
        f"### {target_id}",
        "",
        "#### Load Mode",
        "",
        load_mode,
        "",
        "#### Stage Chain",
        "",
        "1. `base` (transformation) — project + cast the column list below.",
    ]
    if entity.scd == "scd2":
        header.append(
            "2. `scd_history` — SCD2 merge on the natural key  "
            "_[writer policy: load_mode=merge, merge_strategy=scd_type2 — NOT a stage plugin]_."
        )

    table_header = [
        "",
        "#### Field Mapping",
        "",
        "| Source System | Source Table | Source Fields | Target Field | Natural Key "
        "| Data Type | IsNull? | DefaultValue | Partition Field | Notes |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    rows = [
        _field_row(col, source_system, source_table, business_key, overrides)
        for col in entity.columns
    ]

    dq_lines = ["", "#### Data Quality Rules (optional)", ""]
    natural = next((c for c in entity.columns if c.key == "natural"), None)
    if natural is not None:
        dq_lines.append(f"- `{natural.name}` — `not_null` → `reject`")
    for col in entity.columns:
        if col.dq_flag:
            dq_lines.append(f"- `{col.name}` — flagged by `{col.dq_flag}`")

    content = "\n".join([*header, *table_header, *rows, *dq_lines, ""])
    path = f"design/mapping/gold/{entity.id}.md"
    return MappingFile(path=path, content=content, entity_id=entity.id)


def render_all(
    model: LogicalModel,
    catalog: RequirementsCatalog,
    overrides: dict[str, dict[str, str]] | None = None,
) -> list[MappingFile]:
    """Render every entity in the logical model to a mapping file.

    ``overrides`` maps entity id → (target-column → resolved source field) from
    the lineage-disambiguation judgement pass; ``None`` is the deterministic
    default.
    """
    overrides = overrides or {}
    return [
        render_mapping(entity, catalog, overrides.get(entity.id))
        for entity in model.entities
    ]


# --------------------------------------------------------------------------- #
# Transformation-design rendering (silver docs + populated Join Graph / Stage
# Chain on gold docs). This is what turns the mapper from a column-lineage
# renderer into a source-to-target *transformation* author.
# --------------------------------------------------------------------------- #


def _stage_chain_lines(
    design: SilverDesign | GoldDesign, caps: EngineCapabilities | None = None
) -> list[str]:
    """Render the Stage Chain, tagging each stage with its engine realisation.

    The realisation tag (``stage_plugin → dedupe_keep_last`` / ``writer policy:
    …`` / ``engine-native``) makes the B3 contract visible in the doc: a reader
    or the ConfigGenerator sees that ``dedupe`` is the *registered* plugin and
    that ``scd_history`` is a *write policy*, not a stage plugin — closing the
    path that let ``extensions.stage_plugin: scd_history`` reach the D7 silent
    skip. A stage kind the manifest cannot realise gets a loud UNSUPPORTED
    marker instead of being rendered as if it would run.
    """
    caps = caps or load_capabilities()
    lines = ["", "#### Stage Chain", ""]
    if not design.stage_chain:
        lines.append("1. `base` (base) — project + cast the column list below.")
        return lines
    for i, stage in enumerate(design.stage_chain, start=1):
        realisation = caps.stage_kind(stage.kind)
        if realisation is None or not realisation.supported:
            lines.append(
                f"{i}. `{stage.name}` ({stage.kind}) — {stage.pseudocode}  "
                f"_[⚠ UNSUPPORTED — no engine realisation; will NOT run]_"
            )
        else:
            lines.append(
                f"{i}. `{stage.name}` ({stage.kind}) — {stage.pseudocode}  "
                f"_[{realisation.render_tag()}]_"
            )
    return lines


def _unsupported_section(problems: list[UnsupportedConstruct]) -> list[str]:
    """A visible header block listing every unsupported construct in the doc."""
    if not problems:
        return []
    lines = ["", "#### ⚠ Unsupported Constructs", ""]
    lines.append(
        "The engine capability manifest does not declare the following stage(s). "
        "They are surfaced here rather than silently emitted — the engine would "
        "log a warning and pass rows through unchanged (Kingsway D7)."
    )
    lines.append("")
    lines.extend(p.render_marker() for p in problems)
    return lines


def _join_graph_lines(edges: list, *, empty_note: str) -> list[str]:
    lines = ["", "#### Join Graph (optional)", ""]
    if not edges:
        lines.append(f"> {empty_note}")
    else:
        lines.extend(f"- {e.render()}" for e in edges)
    return lines


def render_silver_mapping(
    design: SilverDesign, caps: EngineCapabilities | None = None
) -> MappingFile:
    """Render one silver-layer transformation doc from its :class:`SilverDesign`.

    Matches ``docs/mapping_templates/silver.md``: title, target id, load mode,
    the (now populated) Join Graph for multi-source fan-in, and the Stage Chain
    with per-stage pseudocode + engine-realisation tags.
    """
    caps = caps or load_capabilities()
    target = f"silver.{design.source_system}.{design.name}"
    header = [
        f"## Document Title: [{design.source_system} {design.name} Mapping]",
        "",
        "## silver layer table",
        "",
        f"### Silver layer table containing {design.grain}.",
        "",
        f"### {target}",
        "",
        "#### Load Mode",
        "",
        design.load_mode.render(),
    ]
    join = _join_graph_lines(
        design.join_graph,
        empty_note="Single-source — no join." if not design.is_multi_source
        else "Multi-source, but no join key resolved — confirm the fan-in keys.",
    )
    stages = _stage_chain_lines(design, caps)
    unsupported = _unsupported_section(
        audit_stage_chain(design.name, design.stage_chain, caps)
    )
    sources = ["", "#### Source Inputs", ""]
    sources += [f"- `{s.alias}` → `{s.table}`" for s in design.sources]
    content = "\n".join([*header, *sources, *join, *stages, *unsupported, ""])
    path = f"design/mapping/silver/{design.source_system}/{design.name}.md"
    return MappingFile(path=path, content=content, entity_id=design.silver_entity)


def _semantic_lines(entity_id: str, semantic: SemanticModel) -> list[str]:
    """The Semantic Model section for a fact: measures, relationships, filters."""
    measures = semantic.measures_for(entity_id)
    rels = semantic.relationships_for(entity_id)
    if not measures and not rels:
        return []
    lines = ["", "#### Semantic Model", "", "**Measures**", ""]
    for m in measures:
        fmt = f" — format `{m.format_string}`" if m.format_string else ""
        lines.append(f"- {m.render()}{fmt}")
    if rels:
        lines += ["", "**Relationships**", ""]
        lines += [f"- {r.render()}" for r in rels]
    filters = [m for m in measures if m.filter]
    if filters:
        lines += ["", "**Filters**", ""]
        lines += [f"- `{m.name}` applies `{m.filter}`" for m in filters]
    return lines


def render_gold_mapping(
    entity: LogicalEntity,
    catalog: RequirementsCatalog,
    design: GoldDesign,
    semantic: SemanticModel | None = None,
    overrides: dict[str, str] | None = None,
    caps: EngineCapabilities | None = None,
) -> MappingFile:
    """Render a gold doc with the transformation design threaded in.

    Same field-mapping table as :func:`render_mapping`, but with the Kimball
    **type**, a populated **Join Graph** (multi-silver consolidation + FK
    lookups), a real **Stage Chain** with pseudocode, and — for facts — the
    **Semantic Model** (measures with additivity, relationships, filters).
    """
    caps = caps or load_capabilities()
    target_schema = "dimension" if entity.kind == "dimension" else "fact"
    target_id = f"gold.{target_schema}.{entity.id}"
    silver_name = _silver_source_name(entity, catalog)
    source_system = silver_name
    source_table = f"silver.{silver_name}"
    business_key = _business_key(entity, catalog)
    kind_label = design.fact_type or design.dimension_type or target_schema

    header = [
        f"## Document Title: [{entity.id} Mapping]",
        "",
        "## gold layer table",
        "",
        f"### Gold {target_schema} table ({kind_label}) containing {entity.grain}.",
        "",
        f"### {target_id}",
        "",
        "#### Load Mode",
        "",
        design.load_mode.render(),
    ]

    # Join graph = multi-silver consolidation edges + FK-resolution lookups.
    join_lines = ["", "#### Join Graph (optional)", ""]
    if not design.join_graph and not design.fk_resolutions:
        join_lines.append("> Single-source, no dimension lookups.")
    else:
        for e in design.join_graph:
            join_lines.append(f"- consolidate: {e.render()}")
        for fk in design.fk_resolutions:
            join_lines.append(f"- lookup `{fk.fk_column}`: {fk.render()}")

    stages = _stage_chain_lines(design, caps)
    unsupported = _unsupported_section(
        audit_stage_chain(design.entity_id, design.stage_chain, caps)
    )

    table_header = [
        "",
        "#### Field Mapping",
        "",
        "| Source System | Source Table | Source Fields | Target Field | Natural Key "
        "| Data Type | IsNull? | DefaultValue | Partition Field | Notes |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    rows = [
        _field_row(col, source_system, source_table, business_key, overrides)
        for col in entity.columns
    ]

    dq_lines = ["", "#### Data Quality Rules (optional)", ""]
    natural = next((c for c in entity.columns if c.key == "natural"), None)
    if natural is not None:
        dq_lines.append(f"- `{natural.name}` — `not_null` → `reject`")
    for col in entity.columns:
        if col.dq_flag:
            dq_lines.append(f"- `{col.name}` — flagged by `{col.dq_flag}`")

    semantic_lines = (
        _semantic_lines(entity.id, semantic)
        if semantic is not None and entity.kind == "fact" else []
    )

    content = "\n".join(
        [*header, *join_lines, *stages, *table_header, *rows, *dq_lines,
         *semantic_lines, *unsupported, ""]
    )
    path = f"design/mapping/gold/{entity.id}.md"
    return MappingFile(path=path, content=content, entity_id=entity.id)


def render_design(
    model: LogicalModel,
    catalog: RequirementsCatalog,
    design: TransformationDesign,
    semantic: SemanticModel | None = None,
    overrides: dict[str, dict[str, str]] | None = None,
    caps: EngineCapabilities | None = None,
) -> list[MappingFile]:
    """Render the full transformation design: every silver doc + every gold doc.

    The gold docs carry the design's type/join/stage detail (and, for facts, the
    semantic model when supplied); silver docs are new (the deterministic
    ``render_all`` never produced them). ``overrides`` still feeds lineage
    disambiguation into the gold field mapping. Every stage chain is tagged with
    its engine realisation and any unsupported construct is surfaced in the doc
    (the B3 contract), from a single shared capabilities view.
    """
    overrides = overrides or {}
    caps = caps or load_capabilities()
    files = [render_silver_mapping(s, caps) for s in design.silver]
    for entity in model.entities:
        gold = design.gold_for(entity.id)
        if gold is None:
            files.append(render_mapping(entity, catalog, overrides.get(entity.id)))
        else:
            files.append(render_gold_mapping(
                entity, catalog, gold, semantic, overrides.get(entity.id), caps
            ))
    return files
