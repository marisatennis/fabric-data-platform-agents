"""LLM-judgement overlay for the modelling agents.

The modelling suite is **deterministic at its core**: profiling numbers, logical
structure, and mapping lineage are facts derived in code (:mod:`.profiling`,
:mod:`.logical`, :mod:`.mapping`), not model output. This module adds a thin
*judgement* layer on top for the cases that genuinely benefit from the model —
turning a terse, code-generated data-quality finding into clear, business-facing
prose — **without ever changing the structural fields**.

The contract every helper here upholds, and which the golden-eval harness
(#55693) enforces from the outside:

    judgement may rewrite prose (a finding's ``issue`` / ``remediation`` text);
    it may **never** change structure (a finding's ``id``, ``source_id``,
    ``severity``, or evidence citations).

So a diff of a catalogue before vs. after narration is ``.ok == True`` — the
model made it more readable, not different. Every helper also degrades to its
deterministic input when the model is unavailable or returns nothing parseable:
judgement is an enrichment, never a dependency.
"""

from __future__ import annotations

import json
from typing import Any

from ..discovery.schemas import DataQualityFinding
from .profiling import SourceProfileReport
from .schemas import LogicalColumn, LogicalModel

#: The judgement layer is cheap, low-temperature prose refinement — not the
#: place for a frontier model. Overridable per-agent via runtime config.
DEFAULT_MODEL = "claude-sonnet-4-20250514"
TEMPERATURE = 0.2
MAX_TOKENS = 1500

#: Appended to the calling agent's system prompt. States the one invariant the
#: model must respect so structure survives even a mis-behaving completion —
#: though ``apply_narration`` enforces it in code regardless (prompt is the
#: secondary defence, never the only one).
NARRATION_SYSTEM_SUFFIX = (
    "\n\nYou are refining the wording of data-quality findings that were derived "
    "deterministically from profiling evidence. Rewrite each finding's `issue` and "
    "`remediation` into clear, specific, business-facing prose grounded in the "
    "evidence shown. You must NOT change which finding is which, its severity, or "
    "the source it belongs to — only the wording. If a finding's wording is already "
    "clear, return it unchanged. Respond with a single JSON object keyed by finding "
    'id, e.g. {"DQ-001": {"issue": "...", "remediation": "..."}}. Include only the '
    "findings you are improving."
)


def render_narration_prompt(
    report: SourceProfileReport, findings: list[DataQualityFinding]
) -> str:
    """Render the evidence + findings the model is asked to narrate.

    Pure and deterministic — safe to unit-test without a runtime.
    """
    lines = [
        f"Source system: {report.system_name}",
        f"Tables profiled: {len(report.tables)}; "
        f"total rows: {sum(t.row_count for t in report.tables)}",
        "",
        "Findings to refine (structure is fixed; improve wording only):",
    ]
    for f in findings:
        lines.append(
            f"- {f.id} [{f.severity}] source={f.source_id}\n"
            f"    issue: {f.issue}\n"
            f"    remediation: {f.remediation}"
        )
    return "\n".join(lines)


def parse_narration(content: str) -> dict[str, dict[str, str]]:
    """Extract the ``{finding_id: {issue, remediation}}`` object from a completion.

    Returns ``{}`` on anything unparseable — the caller then keeps the
    deterministic findings unchanged.
    """
    if not content:
        return {}
    try:
        start = content.index("{")
        end = content.rindex("}") + 1
    except ValueError:
        return {}
    try:
        parsed: Any = json.loads(content[start:end])
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for key, val in parsed.items():
        if isinstance(key, str) and isinstance(val, dict):
            prose = {
                k: v
                for k, v in val.items()
                if k in {"issue", "remediation"} and isinstance(v, str) and v.strip()
            }
            if prose:
                out[key] = prose
    return out


def apply_narration(
    findings: list[DataQualityFinding], refined: dict[str, dict[str, str]]
) -> list[DataQualityFinding]:
    """Merge refined prose into findings, preserving every structural field.

    Only ``issue`` and ``remediation`` can change, and only for findings the
    model actually returned. ``id``, ``source_id``, ``severity``, citations, and
    everything else are copied through untouched. This is the code-enforced half
    of the judgement contract — it holds even if the model ignores the prompt.
    """
    if not refined:
        return findings
    out: list[DataQualityFinding] = []
    for f in findings:
        prose = refined.get(f.id)
        if prose:
            out.append(
                f.model_copy(
                    update={
                        "issue": prose.get("issue") or f.issue,
                        "remediation": prose.get("remediation") or f.remediation,
                    }
                )
            )
        else:
            out.append(f)
    return out


# --------------------------------------------------------------------------- #
# Lineage disambiguation (SourceToTargetMapper #56413)
# --------------------------------------------------------------------------- #
#
# The deterministic renderer falls back to ``col.name.lower()`` for a plain
# descriptive column with no recorded ``From <table>.<col>`` provenance — i.e.
# it *assumes* the target column name equals the source column name. When it
# doesn't (a rename, an abbreviation, a split/derived field), that guess is
# wrong. The judgement layer resolves those ambiguous columns against the real
# profiled source schema.
#
# Contract (code-enforced in ``parse_lineage``, not prompt-only): the resolved
# source field must be a **real profiled source column** — the model may pick
# among candidates, never invent lineage. An unrecognised pick is dropped and
# the deterministic guess stands.

LINEAGE_SYSTEM_SUFFIX = (
    "\n\nYou are resolving the source column for target columns whose lineage the "
    "deterministic renderer could only guess (it assumed target name == source "
    "name). For each target column listed, choose the single best-matching source "
    "column from the candidate list — matching on meaning, not just spelling. You "
    "must choose from the candidates verbatim; never invent a column name. If no "
    "candidate is a good match, omit that target column. Respond with a single JSON "
    'object mapping target column name to chosen source column, e.g. '
    '{"customer_name": "cust_full_nm"}.'
)


def render_lineage_prompt(
    entity_id: str,
    ambiguous: list[LogicalColumn],
    candidates: list[tuple[str, str]],
) -> str:
    """Render the ambiguous target columns + candidate source columns.

    ``candidates`` is a list of ``(source_column, data_type)``. Pure and
    deterministic — safe to unit-test without a runtime.
    """
    lines = [
        f"Target entity: {entity_id}",
        "",
        "Candidate source columns (name : type):",
    ]
    lines += [f"- {name} : {dtype}" for name, dtype in candidates]
    lines += ["", "Target columns needing a source (name : type : description):"]
    for c in ambiguous:
        lines.append(f"- {c.name} : {c.data_type} : {c.description or ''}".rstrip())
    return "\n".join(lines)


def parse_lineage(content: str, valid_columns: set[str]) -> dict[str, str]:
    """Extract ``{target_col: source_col}`` from a completion.

    Drops any pick whose source column is not in ``valid_columns`` — the
    code-enforced "never invent lineage" guard. Returns ``{}`` on anything
    unparseable, so the caller keeps the deterministic guess.
    """
    if not content:
        return {}
    try:
        start = content.index("{")
        end = content.rindex("}") + 1
    except ValueError:
        return {}
    try:
        parsed: Any = json.loads(content[start:end])
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, str] = {}
    for target, source in parsed.items():
        if (
            isinstance(target, str)
            and isinstance(source, str)
            and source in valid_columns
        ):
            out[target] = source
    return out


# --------------------------------------------------------------------------- #
# Design join-key resolution (SourceToTargetMapper #56413)
# --------------------------------------------------------------------------- #
#
# After the deterministic pass verifies the inferred FK/join keys it can against
# the profiled schema, the residue — keys whose guessed column genuinely isn't in
# the schema (a keyless calendar dimension whose real join column is
# ``order_datetime``, not ``date``) — goes to the model. Same contract as lineage:
# the chosen column must be a REAL profiled column (``parse_join_resolution``
# validates), so the model maps, never invents.

JOIN_SYSTEM_SUFFIX = (
    "\n\nYou are resolving the source column that joins a fact to a dimension — "
    "the ones the deterministic pass could not confirm against the schema. For "
    "each unresolved foreign key, choose the single best source column from the "
    "candidate list (e.g. a date dimension usually joins on the order/event "
    "timestamp column). Choose from the candidates verbatim; never invent a "
    "column. Omit any you cannot map. Respond with a single JSON object mapping "
    'the FK column to the chosen source column, e.g. {"FK_DateID": "order_datetime"}.'
)


def render_join_prompt(
    fact_id: str,
    unresolved: list[tuple[str, str]],
    candidates: list[tuple[str, str]],
) -> str:
    """Render unresolved FK joins + candidate source columns. Pure/testable.

    ``unresolved`` = ``(fk_column, dimension)`` pairs; ``candidates`` =
    ``(source_column, data_type)``.
    """
    lines = [f"Fact: {fact_id}", "", "Candidate source columns (name : type):"]
    lines += [f"- {name} : {dtype}" for name, dtype in candidates]
    lines += ["", "Foreign keys needing a source column (fk : dimension):"]
    lines += [f"- {fk} : {dim}" for fk, dim in unresolved]
    return "\n".join(lines)


def parse_join_resolution(content: str, valid_columns: set[str]) -> dict[str, str]:
    """Extract ``{fk_column: source_column}``, keeping only real columns.

    A pick whose column is not in ``valid_columns`` is dropped — the model maps
    to a genuine column or the key stays unresolved.
    """
    if not content:
        return {}
    try:
        start = content.index("{")
        end = content.rindex("}") + 1
    except ValueError:
        return {}
    try:
        parsed: Any = json.loads(content[start:end])
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {
        fk: col
        for fk, col in parsed.items()
        if isinstance(fk, str) and isinstance(col, str) and col in valid_columns
    }


NATURAL_KEY_SYSTEM_SUFFIX = (
    "\n\nYou are resolving a silver entity's natural key after schema profiling "
    "proved its proposed key invalid. Choose exactly one real, non-null, unique "
    "source column from the candidates. Prefer the durable business/event "
    "identifier, never a timestamp or measure. Respond only with JSON like "
    '{"natural_key":"order_line_id"}. Omit the key if none is defensible.'
)


def render_natural_key_prompt(
    entity: str, candidates: list[tuple[str, str, int, int, int]],
) -> str:
    lines = [f"Silver entity: {entity}", "", "Candidates (name : type : total : distinct : nulls):"]
    lines += [f"- {name} : {dtype} : {total} : {distinct} : {nulls}"
              for name, dtype, total, distinct, nulls in candidates]
    return "\n".join(lines)


def parse_natural_key_resolution(content: str, valid_columns: set[str]) -> str | None:
    if not content:
        return None
    try:
        parsed: Any = json.loads(content[content.index("{"):content.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError):
        return None
    value = parsed.get("natural_key") if isinstance(parsed, dict) else None
    return value if isinstance(value, str) and value in valid_columns else None


# --------------------------------------------------------------------------- #
# Data-type inference (Modeller #56412)
# --------------------------------------------------------------------------- #
#
# ``logical._logical_type`` maps known source-type tokens and falls back to
# ``"string"`` for anything generic or unrecognised — so a ``TEXT`` column that
# actually holds a date, an amount, or a flag lands as a plain string. The
# judgement layer refines those ``"string"`` defaults to a more specific logical
# type inferred from the column name.
#
# Contract (code-enforced in ``apply_types``, not prompt-only): refinement is
# constrained to the exact vocabulary the deterministic core already emits
# (``ALLOWED_LOGICAL_TYPES``) — the model may sharpen a ``"string"`` default,
# never invent a type; and it only ever touches non-key columns whose type is
# still the ``"string"`` default, so keys, measures, and already-typed columns
# are untouchable.

#: The logical-type vocabulary the rest of the pipeline understands (mirrors the
#: outputs of ``logical._TYPE_MAP``). Judgement may pick only from this set.
ALLOWED_LOGICAL_TYPES = frozenset(
    {"string", "bigint", "double", "decimal(18,2)", "boolean", "date", "timestamp"}
)

TYPE_SYSTEM_SUFFIX = (
    "\n\nYou are refining the logical data type of target columns that defaulted "
    "to `string` because the source declared only a generic text type. For each "
    "column, infer the most specific logical type from its name and description. "
    "You must choose from exactly this set: " + ", ".join(sorted(ALLOWED_LOGICAL_TYPES))
    + ". If the column really is free text, keep `string`. Respond with a single "
    'JSON object mapping column name to logical type, e.g. '
    '{"order_date": "date", "net_amount": "decimal(18,2)"}.'
)


def render_type_prompt(entity_id: str, columns: list[LogicalColumn]) -> str:
    """Render the string-defaulted columns for type refinement. Pure/testable."""
    lines = [f"Target entity: {entity_id}", "", "Columns (name : description):"]
    for c in columns:
        lines.append(f"- {c.name} : {c.description or ''}".rstrip())
    return "\n".join(lines)


def parse_types(content: str) -> dict[str, str]:
    """Extract ``{column: logical_type}``, keeping only allowed types.

    Any type outside :data:`ALLOWED_LOGICAL_TYPES` is dropped — the code-enforced
    "never invent a type" guard. Returns ``{}`` on anything unparseable.
    """
    if not content:
        return {}
    try:
        start = content.index("{")
        end = content.rindex("}") + 1
    except ValueError:
        return {}
    try:
        parsed: Any = json.loads(content[start:end])
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {
        col: dtype
        for col, dtype in parsed.items()
        if isinstance(col, str)
        and isinstance(dtype, str)
        and dtype in ALLOWED_LOGICAL_TYPES
    }


def string_default_columns(model: LogicalModel) -> dict[str, list[LogicalColumn]]:
    """Map entity id → its non-key columns still typed as the ``string`` default.

    These are the only columns type refinement may touch.
    """
    out: dict[str, list[LogicalColumn]] = {}
    for entity in model.entities:
        cols = [
            c for c in entity.columns if c.key is None and c.data_type == "string"
        ]
        if cols:
            out[entity.id] = cols
    return out


def apply_types(
    model: LogicalModel, refined: dict[str, dict[str, str]]
) -> LogicalModel:
    """Return a copy of ``model`` with refined logical types applied.

    Only non-key columns whose type is still the ``"string"`` default can change,
    and only to an allowed type the model actually returned. Every other field —
    keys, measures, already-typed columns, relationships — is preserved.
    """
    if not refined:
        return model
    new_entities = []
    for entity in model.entities:
        col_types = refined.get(entity.id, {})
        if not col_types:
            new_entities.append(entity)
            continue
        new_cols = []
        for c in entity.columns:
            dtype = col_types.get(c.name)
            if (
                c.key is None
                and c.data_type == "string"
                and dtype in ALLOWED_LOGICAL_TYPES
            ):
                new_cols.append(c.model_copy(update={"data_type": dtype}))
            else:
                new_cols.append(c)
        new_entities.append(entity.model_copy(update={"columns": new_cols}))
    return model.model_copy(update={"entities": new_entities})
