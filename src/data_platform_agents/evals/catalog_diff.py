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
from difflib import SequenceMatcher
import re
from typing import Any

from ..discovery.schemas import RequirementsCatalog

# (field name, compare-as-set) per section. Prose fields are intentionally omitted.
_FieldSpec = tuple[str, bool]

_SECTIONS: list[tuple[str, list[_FieldSpec]]] = [
    ("sources", [("contains_pii", False), ("data_classification", False)]),
    ("silver_entities", [("grain", False), ("scd", False), ("business_key", True)]),
    ("dimensions", [("grain", False), ("scd", False), ("source_silver_entity", False)]),
    ("facts",
     [("grain", False), ("conformed_dimensions", True), ("source_silver_entities", True)]),
    ("data_quality_findings", [("source_id", False), ("severity", False)]),
]

_SEP_RE = re.compile(r"[^a-z0-9]+")
_SYNONYMS = {
    "null": "missing", "absent": "missing", "identifier": "id",
    "identifiers": "id", "duplicates": "duplicate", "duplicated": "duplicate",
    "skus": "sku", "position": "snapshot", "dim": "d",
}
_NOISE = {"the", "a", "an", "system", "master", "daily", "nightly", "frequently"}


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
        # Extras are false positives, not harmless decoration. The Kingsway
        # fixture deliberately plants out-of-scope bait; a catalogue that
        # invents an additional source/fact/metric must not pass.
        return not self.missing and not self.extra and not self.changed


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


def _semantic_text(value: Any) -> str:
    tokens = _SEP_RE.sub(" ", str(value or "").casefold()).split()
    return " ".join(_SYNONYMS.get(t, t) for t in tokens if t not in _NOISE)


def _identity(section: str, item: Any) -> str:
    if section == "data_quality_findings":
        return _semantic_text(item.issue)
    name = _semantic_text(item.name)
    if section == "facts":
        tokens = [t for t in name.split() if t not in {"f", "fact", "order"}]
        name = " ".join(tokens)
        if name == "sales" and "line" in _semantic_text(item.grain).split():
            name = "sales line"
    elif section == "metrics":
        name = re.sub(r"\b(?:ex|excluding)\s+vat\b", "", name)
        name = re.sub(r"\bby\s+(?:category|store|channel)\b", "", name)
        name = " ".join(name.split())
        name = {
            "qty on hand": "stock on hand",
            "on hand units": "stock on hand",
            "stockouts": "stockout count",
            "out of stock flag": "stockout count",
            "units": "units sold",
            "markdown spend": "markdown discount spend",
            "discount": "markdown discount spend",
            "discount amount": "markdown discount spend",
            "margin": "gross margin",
            "days cover": "days of cover",
            "shrinkage": "shrinkage units",
        }.get(name, name)
    return name


def _similarity(left: str, right: str) -> float:
    if left == right:
        return 1.0
    a, b = set(left.split()), set(right.split())
    jaccard = len(a & b) / len(a | b) if a or b else 0.0
    return max(jaccard, SequenceMatcher(None, left, right).ratio())


def _item_label(section: str, item: Any) -> str:
    return item.name if section == "facts" else item.id


def _matches(section: str, golden_items: list[Any], actual_items: list[Any]):
    """Greedy maximum semantic matching; catalogue IDs are arbitrary labels."""
    def score(golden_item: Any, actual_item: Any) -> float:
        left, right = _identity(section, golden_item), _identity(section, actual_item)
        base = _similarity(left, right)
        if section == "sources":
            a, b = set(left.split()), set(right.split())
            if min(len(a), len(b)) >= 2 and (a <= b or b <= a):
                return 1.0
        return base

    candidates = sorted(
        ((score(g, a), gi, ai)
         for gi, g in enumerate(golden_items) for ai, a in enumerate(actual_items)),
        reverse=True,
    )
    threshold = {
        "data_quality_findings": 0.45,
        "sources": 0.55,
        "metrics": 0.80,
        "silver_entities": 0.75,
        "dimensions": 0.75,
        "facts": 0.75,
    }[section]
    used_g: set[int] = set()
    used_a: set[int] = set()
    pairs = []
    for score, gi, ai in candidates:
        if score < threshold or gi in used_g or ai in used_a:
            continue
        used_g.add(gi); used_a.add(ai)
        pairs.append((golden_items[gi], actual_items[ai]))
    return pairs, used_g, used_a


def _normalize_field(
    catalog: RequirementsCatalog, section: str, field_name: str,
    value: Any, as_set: bool,
) -> Any:
    source_names = {x.id: _identity("sources", x) for x in catalog.sources}
    silver_names = {x.id: _identity("silver_entities", x) for x in catalog.silver_entities}
    if section == "data_quality_findings" and field_name == "source_id":
        value = source_names.get(value, value)
    elif section == "dimensions" and field_name == "source_silver_entity":
        value = silver_names.get(value, value)
    elif section == "facts" and field_name == "source_silver_entities":
        value = [silver_names.get(x, x) for x in value or []]
    elif field_name == "conformed_dimensions":
        value = [_semantic_text(x) for x in value or []]
    elif field_name in {"grain", "business_key"}:
        value = ([_semantic_text(x) for x in value] if isinstance(value, list)
                 else _semantic_text(value))
    return frozenset(value or []) if as_set else value


def _diff_section(
    section: str,
    golden_items: list[Any],
    actual_items: list[Any],
    fields: list[_FieldSpec],
    golden_catalog: RequirementsCatalog,
    actual_catalog: RequirementsCatalog,
) -> SectionDiff:
    diff = SectionDiff(section=section)
    pairs, used_g, used_a = _matches(section, golden_items, actual_items)
    diff.missing = sorted(_item_label(section, x) for i, x in enumerate(golden_items) if i not in used_g)
    diff.extra = sorted(_item_label(section, x) for i, x in enumerate(actual_items) if i not in used_a)

    for golden_item, actual_item in pairs:
        diff.matched += 1
        changes: dict[str, tuple[Any, Any]] = {}
        for fname, as_set in fields:
            g = _normalize_field(golden_catalog, section, fname,
                                 getattr(golden_item, fname, None), as_set)
            a = _normalize_field(actual_catalog, section, fname,
                                 getattr(actual_item, fname, None), as_set)
            if g != a:
                # store readable values (sorted lists for sets)
                changes[fname] = (
                    sorted(g) if as_set else g,
                    sorted(a) if as_set else a,
                )
        if changes:
            diff.changed.append(ItemDiff(id=_item_label(section, golden_item), changes=changes))
    return diff


def _metrics(catalog: RequirementsCatalog) -> list[Any]:
    return [m for f in catalog.facts for m in f.metrics]


def diff_catalogs(actual: RequirementsCatalog, golden: RequirementsCatalog) -> CatalogDiff:
    """Diff an actual catalogue against a golden reference (structural fields)."""
    sections = [
        _diff_section(name, getattr(golden, name), getattr(actual, name), fields,
                      golden, actual)
        for name, fields in _SECTIONS
    ]
    # metrics are nested under facts — diff them by id too.
    sections.append(
        _diff_section("metrics", _metrics(golden), _metrics(actual), [], golden, actual)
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
