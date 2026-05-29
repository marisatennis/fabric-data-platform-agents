"""Models for the contradiction finder (#55685).

The finder compares newly extracted items against existing catalog state and
surfaces genuine contradictions. It NEVER resolves them — each becomes an
open question carrying BOTH conflicting sources, so a consultant can engage.
This is the "killer feature": the moment the agent says *these two statements
can't both be true — someone needs to decide.*
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..schemas import Phase, Severity, SourceCitation

#: The kinds of contradiction the design calls out explicitly.
ContradictionKind = Literal[
    "questionnaire-vs-transcript",
    "transcript-vs-transcript",
    "requirement-vs-approved-decision",
    "requirement-vs-requirement",
    "other",
]


class ConflictSide(BaseModel):
    """One side of a contradiction. Carries its source so both ends are
    citable. ``citation`` is the structured source when the side comes from a
    freshly extracted item; ``catalog_ref`` is the existing catalog/decision ID
    when the side is something already recorded. At least one should be set."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    description: str = Field(min_length=1)
    citation: SourceCitation | None = None
    catalog_ref: str | None = None  # e.g. "US-003" or "D-0001"


class ContradictionFinding(BaseModel):
    """A single surfaced contradiction → becomes one open question."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    kind: ContradictionKind = "other"
    question: str = Field(min_length=1, description="Neutral open question for the consultant")
    severity: Severity = "medium"
    suggested_phase: Phase | None = None
    side_a: ConflictSide
    side_b: ConflictSide
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class ContradictionReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    findings: list[ContradictionFinding] = Field(default_factory=list)
    open_questions_added: list[str] = Field(default_factory=list)   # OQ ids
    skipped_existing: list[str] = Field(default_factory=list)        # already-open OQ ids
    dropped: list[str] = Field(default_factory=list)                 # malformed findings

    def summary_line(self) -> str:
        return (f"contradictions={len(self.findings)} "
                f"open_questions_added={len(self.open_questions_added)} "
                f"skipped={len(self.skipped_existing)}")
