"""Deterministic semantic-model engine (#56413 — the reporting layer).

Derives the semantic model (measures + relationships) from the catalog metrics,
the logical model's FK relationships, and the transformation design's fact
**types**. The type is load-bearing: it decides a measure's additivity, which
decides whether summing it across time is correct.

Aggregation family is inferred from the metric's name + definition wording
(``"sum of"`` → SUM, ``"count of"`` → COUNT, ``"distinct"`` → DISTINCTCOUNT,
arithmetic/ratio/cross-fact → ``derived``). Everything the wording can't pin down
exactly — every derived measure, every semi-additive one — is emitted with
``inferred=True`` so judgement or a human confirms the expression.
"""

from __future__ import annotations

import re

from ..discovery.schemas import Fact, RequirementsCatalog
from .schemas import LogicalModel
from .schemas.semantic import (
    Additivity,
    Aggregation,
    SemanticMeasure,
    SemanticModel,
    SemanticRelationship,
)
from .schemas.transform import TransformationDesign

# Wording → aggregation family. Order matters: derived signals win.
# Kept deliberately tight — a bare "/" matches slashes in prose ("return/exchange")
# and "×" appears in unit conversions, so we require real arithmetic-between-
# quantities or cross-fact/time-intelligence signals, not any punctuation.
_DERIVED_SIGNALS = ("÷", " minus ", " − ", "ratio", "trailing",
                    "from f_", "days of cover", "divided by")
_DISTINCT_SIGNALS = ("distinct", "unique", "number of distinct")
_COUNT_SIGNALS = ("count of", "daily count", " count ", "number of", "count(")
_AVG_SIGNALS = ("average", " avg ", "mean ")

_MONEY_SIGNALS = ("revenue", "margin", "spend", "cost", "price", "takings", "£", "sales value")
_FILTER_RE = re.compile(r"(?P<col>[a-z_][a-z0-9_]*)\s*=\s*(?P<val>'[^']*'|\"[^\"]*\"|\d+)")


def _slug_col(name: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", name.lower())).strip("_")


def _infer_aggregation(text: str) -> tuple[Aggregation, bool]:
    """(aggregation, derived) from lowercased ``name + definition``."""
    if any(sig in text for sig in _DERIVED_SIGNALS):
        return "derived", True
    if any(sig in text for sig in _DISTINCT_SIGNALS):
        return "distinct_count", False
    if any(sig in text for sig in _COUNT_SIGNALS):
        return "count", False
    if any(sig in text for sig in _AVG_SIGNALS):
        return "average", False
    return "sum", False


def _infer_additivity(aggregation: Aggregation, derived: bool, fact_type: str | None) -> Additivity:
    if derived or aggregation == "derived":
        return "non_additive"
    # A periodic-snapshot balance is summable across every dim except time.
    if fact_type == "periodic_snapshot" and aggregation in ("sum", "average"):
        return "semi_additive"
    return "additive"


def _extract_filter(definition: str) -> str | None:
    m = _FILTER_RE.search(definition.lower())
    return f"{m.group('col')} = {m.group('val')}" if m else None


def _format_string(text: str, aggregation: Aggregation) -> str | None:
    if any(sig in text for sig in _MONEY_SIGNALS):
        return "£#,##0.00"
    if aggregation in ("count", "distinct_count"):
        return "#,##0"
    if aggregation == "derived":
        return "#,##0.0"
    return None


def _expression(
    fact: str, base_col: str, aggregation: Aggregation, filt: str | None,
    additivity: Additivity, definition: str,
) -> str:
    if aggregation == "derived":
        return definition.strip()
    if aggregation == "sum":
        expr = f"SUM({fact}[{base_col}])"
    elif aggregation == "average":
        expr = f"AVERAGE({fact}[{base_col}])"
    elif aggregation == "distinct_count":
        expr = f"DISTINCTCOUNT({fact}[{base_col}])"
    else:  # count
        expr = f"COUNTROWS({fact})"
    if filt:
        col, val = (p.strip() for p in filt.split("=", 1))
        expr = f"CALCULATE({expr}, {fact}[{col}] = {val})"
    if additivity == "semi_additive":
        # Semi-additive: point-in-time over the date dimension.
        expr = (f"CALCULATE({expr}, LASTDATE(d_date[date]))  "
                "-- semi-additive: sum across non-date dims, last value over time")
    return expr


def build_measures_for_fact(fact: Fact, fact_type: str | None) -> list[SemanticMeasure]:
    measures: list[SemanticMeasure] = []
    for metric in fact.metrics:
        text = f"{metric.name} {metric.definition}".lower()
        aggregation, derived = _infer_aggregation(text)
        additivity = _infer_additivity(aggregation, derived, fact_type)
        base_col = _slug_col(metric.name)
        filt = _extract_filter(metric.definition)
        expr = _expression(fact.name, base_col, aggregation, filt, additivity,
                           metric.definition)
        measures.append(SemanticMeasure(
            name=metric.name, fact=fact.name, aggregation=aggregation,
            additivity=additivity, expression=expr,
            base_column=None if aggregation in ("derived", "count") else base_col,
            format_string=_format_string(text, aggregation), filter=filt,
            derived=derived,
            inferred=derived or additivity == "semi_additive",
            description=metric.definition,
        ))
    return measures


def build_relationships(model: LogicalModel) -> list[SemanticRelationship]:
    """Fact→dimension relationships from the logical model's FK relationships."""
    rels: list[SemanticRelationship] = []
    for r in model.relationships:
        rels.append(SemanticRelationship(
            from_table=r.from_entity, from_column=r.from_column,
            to_table=r.to_entity, to_column=r.to_column,
            cardinality=r.cardinality, cross_filter="single", active=True,
        ))
    return rels


def build_semantic_model(
    catalog: RequirementsCatalog,
    model: LogicalModel,
    design: TransformationDesign,
) -> SemanticModel:
    """Build the full semantic model: measures per fact + relationships."""
    measures: list[SemanticMeasure] = []
    for fact in catalog.facts:
        gold = design.gold_for(fact.name)
        fact_type = gold.fact_type if gold else None
        measures.extend(build_measures_for_fact(fact, fact_type))
    return SemanticModel(
        measures=measures, relationships=build_relationships(model)
    )
