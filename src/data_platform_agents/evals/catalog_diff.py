"""Golden diff for requirements catalogues (#55693).

Compares an **actual** catalogue (what the agents produced) against a **golden**
reference (the hand-authored ground truth shipped with an engagement fixture),
and reports what's missing, extra, or structurally changed — per section.

Design: compare **structural** fields (ids, types, keys, grain, SCD,
relationships, severity), not prose (issue text, definitions, descriptions).
An agent that words a requirement differently but gets the structure right should
pass; one that drops a source or a fact, or gets a grain/SCD/FK wrong, should not.
This is the measurement the golden-test harness runs against a fixture, and the
guardrail for when the agents start using LLM judgement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..discovery.schemas import RequirementsCatalog

# (field name, compare-as-set) per section. Prose fields are intentionally omitted.
_FieldSpec = tuple[str, bool]

_SECTIONS: list[tuple[str, str, list[_FieldSpec]]] = [
    ("sources", "id", [("name", False), ("contains_pii", False), ("data_classification", False)]),
    ("silver_entities", "id",
     [("name", False), ("grain", False), ("scd", False), ("business_key", True)]),
    ("dimensions", "id",
     [("name", False), ("grain", False), ("scd", False), ("source_silver_entity", False)]),
    ("facts", "name",
     [("grain", False), ("conformed_dimensions", True), ("source_silver_entities", True)]),
    ("data_quality_findings", "id", [("source_id", False), ("severity", False)]),
]


@dataclass
class ItemDiff:
    """A matched item whose structural fields differ from golden."""

    id: str
    changes: dict[str, tuple[Any, Any]]  # field -> (golden, actual)


@dataclass
class SectionDiff:
    """Diff for one catalogue section."""

    section: str
    missing: list[str] = field(default_factory=list)   # in golden, not produced
    extra: list[str] = field(default_factory=list)     # produced, not in golden
    changed: list[ItemDiff] = field(default_factory=list)
    matched: int = 0

    @property
    def ok(self) -> bool:
        return not self.missing and not self.changed


@dataclass
class CatalogDiff:
    """Full golden diff across all compared sections."""

    sections: list[SectionDiff]

    @property
    def ok(self) -> bool:
        return all(s.ok for s in self.sections)

    def counts(self) -> dict[str, int]:
        return {
            "missing": sum(len(s.missing) for s in self.sections),
            "extra": sum(len(s.extra) for s in self.sections),
            "changed": sum(len(s.changed) for s in self.sections),
            "matched": sum(s.matched for s in self.sections),
        }


def _normalize(value: Any, as_set: bool) -> Any:
    if as_set:
        return frozenset(value or [])
    return value


def _diff_section(
    section: str,
    golden_items: list[Any],
    actual_items: list[Any],
    key: str,
    fields: list[_FieldSpec],
) -> SectionDiff:
    golden = {getattr(i, key): i for i in golden_items}
    actual = {getattr(i, key): i for i in actual_items}

    diff = SectionDiff(section=section)
    diff.missing = sorted(set(golden) - set(actual))
    diff.extra = sorted(set(actual) - set(golden))

    for item_id in sorted(set(golden) & set(actual)):
        diff.matched += 1
        changes: dict[str, tuple[Any, Any]] = {}
        for fname, as_set in fields:
            g = _normalize(getattr(golden[item_id], fname, None), as_set)
            a = _normalize(getattr(actual[item_id], fname, None), as_set)
            if g != a:
                # store readable values (sorted lists for sets)
                changes[fname] = (
                    sorted(g) if as_set else g,
                    sorted(a) if as_set else a,
                )
        if changes:
            diff.changed.append(ItemDiff(id=item_id, changes=changes))
    return diff


def _metrics(catalog: RequirementsCatalog) -> list[Any]:
    return [m for f in catalog.facts for m in f.metrics]


def diff_catalogs(actual: RequirementsCatalog, golden: RequirementsCatalog) -> CatalogDiff:
    """Diff an actual catalogue against a golden reference (structural fields)."""
    sections = [
        _diff_section(name, getattr(golden, name), getattr(actual, name), key, fields)
        for name, key, fields in _SECTIONS
    ]
    # metrics are nested under facts — diff them by id too.
    sections.append(
        _diff_section("metrics", _metrics(golden), _metrics(actual), "id", [("name", False)])
    )
    return CatalogDiff(sections=sections)


def render_diff(diff: CatalogDiff) -> str:
    """Human-readable diff report."""
    c = diff.counts()
    status = "PASS" if diff.ok else "FAIL"
    lines = [
        f"Golden catalogue diff: {status}",
        f"  matched={c['matched']}  missing={c['missing']}  "
        f"extra={c['extra']}  changed={c['changed']}",
        "",
    ]
    for s in diff.sections:
        if s.ok and not s.extra:
            continue
        lines.append(f"[{s.section}]")
        for m in s.missing:
            lines.append(f"  - MISSING  {m}")
        for e in s.extra:
            lines.append(f"  + EXTRA    {e}")
        for ch in s.changed:
            for fname, (g, a) in ch.changes.items():
                lines.append(f"  ~ CHANGED  {ch.id}.{fname}: golden={g!r} actual={a!r}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
