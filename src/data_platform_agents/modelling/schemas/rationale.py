"""Model rationale — *why* the model is shaped the way it is (#58356).

The Modeller used to transcribe: it read ``catalog.facts`` and
``catalog.dimensions`` and copied them into a logical model. Under the
discovery/modelling split, discovery emits **requirements** (metrics, stories,
use cases) and the Modeller must *decide* the model — which metrics collapse
into one fact, what grain that fact has, which dimensions it needs, which
dimensions conform across facts.

A decision without its reasoning is not auditable, and for a KPMG deliverable
the reasoning *is* the product. This module is where the reasoning is recorded.
Every derived fact and dimension carries: what drove it (which requirements),
the grain chosen and why, the type classification and its basis, and the
citations carried through from the requirements — so the provenance chain runs

    requirement → citation → modelling rationale → mapping → built table

end to end. ``inferred`` marks a decision the deterministic layer had to guess
(e.g. a grain read out of story prose); those are exactly the calls the LLM
judgement overlay is asked to confirm, and the ones a human should review.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FactType = Literal["transaction", "periodic_snapshot", "accumulating_snapshot", "factless"]
DimensionType = Literal["conformed", "standalone", "role_playing", "junk", "degenerate", "bridge"]

DecisionBasis = Literal[
    "explicit",  # the requirement stated it (e.g. metric placement / grain wording)
    "inferred",  # derived deterministically from prose — a guess worth reviewing
    "judgement",  # resolved by the LLM overlay
    "default",  # nothing said; the modelling default applied
]


class Provenance(BaseModel):
    """What a decision traces back to. IDs into the requirements catalogue plus
    the count of citations carried through — the audit trail, not prose."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    metrics: list[str] = Field(default_factory=list)  # M-###
    user_stories: list[str] = Field(default_factory=list)  # US-###
    use_cases: list[str] = Field(default_factory=list)  # UC-###
    citations: int = 0


class FactRationale(BaseModel):
    """Why this fact exists, at this grain, of this type."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    fact_name: str = Field(min_length=1)
    grain: str = Field(min_length=1)
    grain_basis: DecisionBasis
    fact_type: FactType
    fact_type_basis: DecisionBasis
    #: One line a reviewer can read: "4 metrics measured per order line collapse
    #: into one transaction fact." This is the sentence M1 exists to produce.
    rationale: str = Field(min_length=1)
    provenance: Provenance
    #: The metrics this fact carries — the "many requirements, one fact" record.
    consolidates_metrics: list[str] = Field(default_factory=list)


class DimensionRationale(BaseModel):
    """Why this dimension exists and whether it conforms across facts."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dimension_name: str = Field(min_length=1)
    dimension_type: DimensionType
    #: Facts that reference it. Two or more ⇒ conformed — the reuse that makes
    #: it "one model serving many requirements" rather than a star per report.
    referenced_by_facts: list[str] = Field(default_factory=list)
    basis: DecisionBasis
    rationale: str = Field(min_length=1)
    provenance: Provenance


class ModelRationale(BaseModel):
    """The full record of how the model was decided from the requirements.

    Rendered alongside the model and carried into the mapping docs, so the
    "why" survives to the deliverable rather than living only in the modeller's
    head at the moment it ran.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    facts: list[FactRationale] = Field(default_factory=list)
    dimensions: list[DimensionRationale] = Field(default_factory=list)
    #: Requirements that reached the Modeller but drove no structure — surfaced,
    #: not dropped, so a metric that fell through the grain grouping is visible
    #: (the same silent-starvation family as the #58346 gates).
    unmodelled_metrics: list[str] = Field(default_factory=list)

    @property
    def inferred_count(self) -> int:
        """Decisions the deterministic layer guessed — the review queue."""
        return (
            sum(1 for f in self.facts if f.grain_basis == "inferred")
            + sum(1 for f in self.facts if f.fact_type_basis == "inferred")
            + sum(1 for d in self.dimensions if d.basis == "inferred")
        )
