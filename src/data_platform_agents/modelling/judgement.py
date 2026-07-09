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
