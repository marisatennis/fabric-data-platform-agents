"""Proposal, classification, and report models for the catalog maintainer (#55684).

The maintainer's LLM step produces *proposals* — not finished catalog items.
Each proposal carries a :data:`Classification` saying how it relates to the
*existing* catalog (is this new, a duplicate, a refinement of an existing
requirement, a withdrawal, or a contradiction?). The deterministic merge
engine in :mod:`.catalog_merge` turns proposals into real
:class:`~...schemas.RequirementsCatalog` items and enforces the discipline:
it allocates IDs, skips duplicates, supersedes refined items (audit trail, no
deletion), and flags withdrawals/contradictions for a human or #55685.

Keeping proposals separate from schema items is deliberate: the LLM never
hands us a finished catalog (Option A), so it can't silently drop or mangle
existing rows. It only ever *adds* — and the merge engine decides what that
addition means relative to what's already there.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..schemas import Phase, SourceCitation

#: How a proposal relates to the existing catalog.
#:   new         — nothing like it exists; add it.
#:   duplicate   — already present (idempotent re-run); skip.
#:   refines     — a better/changed version of ``target_id``; add new + retire old.
#:   withdraws   — the artifact retracts ``target_id``; flag for human (don't auto-retire).
#:   contradicts — conflicts with ``target_id``; flag for the contradiction finder (#55685).
Classification = Literal["new", "duplicate", "refines", "withdraws", "contradicts"]

#: Decision agreement state (mirrors the #56355 follow-up idea so the maintainer
#: can record whether a decision was actually agreed vs merely proposed/deferred).
DecisionState = Literal["agreed", "proposed", "deferred"]


class _ProposalBase(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    classification: Classification = "new"
    #: The existing catalog ID this proposal relates to. Required (validated in
    #: the merge engine, not here) when classification != 'new'/'duplicate'-by-
    #: content. None for genuinely new items.
    target_id: str | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class RequirementProposal(_ProposalBase):
    """A proposed user story (from a stated or implied requirement)."""

    kind: Literal["stated", "implied"] = "stated"
    story: str = Field(min_length=1)
    #: Title of the use case this story belongs under. The merge engine matches
    #: it to an existing UseCase by title or creates a placeholder one.
    use_case_title: str = Field(min_length=1)
    owner_name: str | None = None
    owner_role: str | None = None
    inference_rationale: str | None = None
    citation: SourceCitation


class OpenQuestionProposal(_ProposalBase):
    """A proposed open question. Open questions are resolved by humans, never
    superseded by the maintainer — so only 'new'/'duplicate' apply."""

    question: str = Field(min_length=1)
    blocking: bool = False
    suggested_phase: Phase | None = None
    citation: SourceCitation


class DecisionProposal(_ProposalBase):
    """A proposed decision-log index row. The authoritative ADR is the decision
    tracker's job (#55683); the maintainer only records the index summary."""

    title: str = Field(min_length=1)
    decision_state: DecisionState = "agreed"
    summary: str = Field(min_length=1)
    decided_by: str | None = None
    citation: SourceCitation
    #: Live requirement (user-story) IDs this decision removes / de-scopes.
    #: The maintainer retires draft requirements listed here (audit-linked to
    #: this decision) so a de-scoping decision can't leave a stale requirement
    #: behind. Approved requirements are flagged instead (an ADR is required).
    removes_requirement_ids: list[str] = Field(default_factory=list)


class CatalogProposals(BaseModel):
    """The maintainer LLM's output: proposals across the catalog families."""

    model_config = ConfigDict(extra="ignore")

    requirements: list[RequirementProposal] = Field(default_factory=list)
    open_questions: list[OpenQuestionProposal] = Field(default_factory=list)
    decisions: list[DecisionProposal] = Field(default_factory=list)


# ----- report -------------------------------------------------------------


class Contradiction(BaseModel):
    """A proposal that conflicts with an existing item — escalated, not written."""

    model_config = ConfigDict(extra="ignore")

    target_id: str
    existing_text: str
    proposed_text: str
    note: str = ""


class Withdrawal(BaseModel):
    """A proposal that retracts an existing item — flagged for human action."""

    model_config = ConfigDict(extra="ignore")

    target_id: str
    proposed_text: str
    note: str = ""


class Dropped(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reason: str
    raw: dict = Field(default_factory=dict)


class MaintainerReport(BaseModel):
    """What the maintainer did to the catalog in one run. Returned to the caller
    and summarised into the write-log note."""

    model_config = ConfigDict(extra="ignore")

    added: list[str] = Field(default_factory=list)            # new catalog IDs
    superseded: list[tuple[str, str]] = Field(default_factory=list)  # (old_id, new_id)
    #: (requirement_id, decision_id) — draft requirements retired because a
    #: decision de-scoped them. Distinct from `superseded` (refinement).
    retired_by_decision: list[tuple[str, str]] = Field(default_factory=list)
    skipped_duplicates: list[str] = Field(default_factory=list)      # target IDs
    #: (target_id, citation_type) — repeat mentions consolidated onto an
    #: existing requirement instead of minting a new one (#58345). Distinct
    #: from `skipped_duplicates`, which is the re-ingest case where the same
    #: citation is already recorded and there is nothing new to attach.
    merged: list[tuple[str, str]] = Field(default_factory=list)
    flagged_contradictions: list[Contradiction] = Field(default_factory=list)
    flagged_withdrawals: list[Withdrawal] = Field(default_factory=list)
    dropped: list[Dropped] = Field(default_factory=list)      # unmappable proposals

    @property
    def wrote_anything(self) -> bool:
        return bool(self.added or self.superseded or self.retired_by_decision)

    def summary_line(self) -> str:
        return (
            f"added={len(self.added)} superseded={len(self.superseded)} "
            f"retired_by_decision={len(self.retired_by_decision)} "
            f"merged={len(self.merged)} "
            f"dup={len(self.skipped_duplicates)} "
            f"contradictions={len(self.flagged_contradictions)} "
            f"withdrawals={len(self.flagged_withdrawals)} dropped={len(self.dropped)}"
        )
