"""Semantic-model schema (#56413 — the reporting layer).

Beyond *how the tables are built* (transform design), a fact needs a semantic
model for reporting: **measures** (with the right aggregation + additivity),
**relationships** (fact → conformed dimension), and **filters**. The additivity
is not free choice — it follows from the fact **type**: a transaction fact's
measures are fully additive; a periodic-snapshot measure (stock on hand, account
balance) is *semi-additive* — summable across every dimension except time, where
it must be taken at a point (``LASTDATE``) or averaged. Encoding that here is the
difference between a measure that reports correctly and one that silently
double-counts a balance across days.

Complex measures — ratios, cross-fact time-intelligence, multi-measure
arithmetic — are captured as ``derived`` with the definition as pseudocode and
``inferred=True``: the engine names the measure and its shape, and flags that the
exact expression needs judgement/human confirmation rather than guessing it.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .logical_model import Cardinality

#: The aggregation family of a measure. ``derived`` = a calculation over other
#: measures / another fact (ratio, running total, arithmetic) rather than a
#: single-column rollup.
Aggregation = Literal[
    "sum", "count", "distinct_count", "average", "min", "max", "derived"
]

#: How a measure behaves when summed across dimensions. Driven by the fact type.
Additivity = Literal[
    "additive",       # summable across every dimension (transaction facts)
    "semi_additive",  # summable across all but time (snapshot balances)
    "non_additive",   # ratios/derived — never plainly summable
]

#: Semantic relationship cross-filter direction.
CrossFilter = Literal["single", "both"]


class SemanticRelationship(BaseModel):
    """A relationship in the semantic model: fact FK → conformed-dimension key."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    from_table: str = Field(min_length=1)   # fact
    from_column: str = Field(min_length=1)  # FK column
    to_table: str = Field(min_length=1)     # dimension
    to_column: str = Field(min_length=1)    # dimension key
    cardinality: Cardinality = "many-to-one"
    cross_filter: CrossFilter = "single"
    active: bool = True

    def render(self) -> str:
        state = "" if self.active else " (inactive)"
        arrow = "<->" if self.cross_filter == "both" else "->"
        return (
            f"`{self.from_table}[{self.from_column}]` {arrow} "
            f"`{self.to_table}[{self.to_column}]` ({self.cardinality}){state}"
        )


class SemanticMeasure(BaseModel):
    """A measure on a fact: its aggregation, additivity, and expression."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    fact: str = Field(min_length=1)
    aggregation: Aggregation
    additivity: Additivity
    expression: str = Field(min_length=1)  # DAX-ish pseudocode
    base_column: str | None = None
    format_string: str | None = None
    filter: str | None = None       # e.g. "qty_on_hand = 0"
    derived: bool = False           # references other measures / another fact
    #: Set when the expression is a best-effort skeleton the judgement layer or a
    #: human should confirm (all ``derived`` measures, and semi-additive ones).
    inferred: bool = False
    description: str | None = None

    def render(self) -> str:
        bits = [f"`{self.name}` [{self.aggregation}/{self.additivity}]"]
        bits.append(f"= `{self.expression}`")
        if self.filter:
            bits.append(f"filter: `{self.filter}`")
        if self.inferred:
            bits.append("*(inferred — confirm)*")
        return " ".join(bits)


class SemanticModel(BaseModel):
    """The semantic model for an engagement: measures + relationships per fact."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    generated_by: str = "modelling semantic design (#56413)"
    measures: list[SemanticMeasure] = Field(default_factory=list)
    relationships: list[SemanticRelationship] = Field(default_factory=list)

    def measures_for(self, fact: str) -> list[SemanticMeasure]:
        return [m for m in self.measures if m.fact == fact]

    def relationships_for(self, fact: str) -> list[SemanticRelationship]:
        return [r for r in self.relationships if r.from_table == fact]
