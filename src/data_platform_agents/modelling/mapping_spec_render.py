"""Render a :class:`MappingSpec` to the human-readable mapping ``.md``.

The spec is the contract; this is its projection for a human reviewer. The
markdown deliberately matches the shape ``MappingParser`` and the consultants
already know (Document Title / Load Mode / Stage Chain / Field Mapping pipe
table / Join Graph / Data Quality Rules), so nothing downstream has to change
to *read* it — but the source of truth is now the structured spec, and this
file only ever renders it. There is no path back from prose to spec, and there
shouldn't be: the Mapper emits the spec, the build suite consumes the spec, and
this markdown exists for people.
"""

from __future__ import annotations

from dataclasses import dataclass

from .schemas.mapping_spec import FieldMapping, MappingSpec


@dataclass
class RenderedMapping:
    """A rendered doc: where it lives + its markdown. Mirrors ``MappingFile``."""

    path: str
    content: str
    target_id: str


def _yn(value: bool) -> str:
    return "Yes" if value else "No"


def _source_cell(f: FieldMapping) -> str:
    if f.generated:
        return f"`{f.generated}`"
    return " + ".join(f.source_fields)


def _field_row(spec: MappingSpec, f: FieldMapping) -> str:
    src = spec.sources[0] if spec.sources else None
    system = src.system if src else ""
    table = src.table if src else ""
    natural = _yn(f.role == "natural")
    notes = f.notes or ""
    if f.role == "measure":
        notes = (notes + " (measure)").strip()
    if f.references:
        notes = (notes + f" → {f.references}").strip()
    if f.dq_flag:
        notes = f"{notes} (see {f.dq_flag})".strip()
    return (
        f"| {system} | {table} | {_source_cell(f)} | {f.target_field} "
        f"| {natural} | {f.data_type.upper()} | {_yn(f.nullable)} "
        f"| {f.default or ''} | {_yn(f.partition)} | {notes} |"
    )


def render_spec(spec: MappingSpec) -> RenderedMapping:
    """Render one spec to its mapping ``.md``."""
    target_schema = spec.target_kind if spec.target_kind != "silver_entity" else "silver"
    lines: list[str] = [
        f"## Document Title: [{spec.target_id} Mapping]",
        "",
        f"## {spec.layer} layer table",
        "",
        f"### {spec.layer.capitalize()} {target_schema} table containing {spec.grain}.",
        "",
        f"### {spec.target_id}",
        "",
        "#### Load Mode",
        "",
        (f"- Incremental --> [{spec.watermark}]"
         if spec.load_mode == "incremental" else "- Full"),
        "",
        "#### Stage Chain",
        "",
    ]
    if spec.stages:
        for i, st in enumerate(spec.stages, 1):
            opts = f" {st.options}" if st.options else ""
            lines.append(f"{i}. `{st.kind}`{opts}")
    else:
        lines.append("1. `base` (transformation) — project + cast the columns below.")

    # Join Graph — populated from real edges, so the parser can read join keys
    # (A4b). Only rendered when there are joins to show.
    if spec.joins:
        lines += ["", "#### Join Graph", ""]
        for j in spec.joins:
            lines.append(f"- {j.kind}: `{j.left}` {j.how} join `{j.right}`")

    lines += [
        "",
        "#### Field Mapping",
        "",
        "| Source System | Source Table | Source Fields | Target Field | Natural Key "
        "| Data Type | IsNull? | DefaultValue | Partition Field | Notes |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    lines += [_field_row(spec, f) for f in spec.fields]

    if spec.dq_rules:
        lines += ["", "#### Data Quality Rules", ""]
        for r in spec.dq_rules:
            tag = f" (see {r.finding})" if r.finding else ""
            lines.append(f"- `{r.field}` — `{r.check}` → `{r.action}`{tag}")

    if spec.custom:
        lines += ["", "#### Custom Constructs (needs review)", ""]
        for c in spec.custom:
            lines.append(f"- **{c.name}** — {c.reason}")

    lines.append("")
    path = f"design/mapping/{spec.layer}/{spec.target_id.split('.')[-1]}.md"
    return RenderedMapping(path=path, content="\n".join(lines),
                           target_id=spec.target_id)
