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

from ..discovery.schemas import RequirementsCatalog
from .schemas import LogicalColumn, LogicalEntity, LogicalModel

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
        header.append("2. `scd_history` — SCD2 merge on the natural key.")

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
