"""Models for the gap-analyst sub-agent (#55686)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..schemas import Phase, Severity

GapKind = Literal[
    "missing_owner",        # an item has a TBD / unassigned owner
    "open_question",        # an unresolved open question
    "missing_source_detail",   # source lacks access/cadence/owners for the phase
    "missing_dq_findings",  # a source has no data-quality findings (sources_quality)
    "missing_design",       # no facts/dimensions/metrics/NFRs (design_refinement)
    "no_user_stories",      # a use case with no stories
    "unlinked_requirement", # a story not linked to sources/metrics
]


class Gap(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    kind: GapKind
    description: str = Field(min_length=1)
    item_ref: str | None = None          # the catalog id the gap is about
    owner_name: str | None = None        # who can close it, if known
    owner_email: str | None = None
    severity: Severity = "medium"


class EmailDraft(BaseModel):
    """A follow-up email DRAFT. Never sent — the consultant reviews and sends.
    The drafts-only guard is enforced when these are produced."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    to_name: str
    to_email: str | None = None
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)
    about_refs: list[str] = Field(default_factory=list)


class GapReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    phase: Phase
    gaps: list[Gap] = Field(default_factory=list)
    agenda_markdown: str = ""
    email_drafts: list[EmailDraft] = Field(default_factory=list)

    def summary_line(self) -> str:
        return f"phase={self.phase} gaps={len(self.gaps)} email_drafts={len(self.email_drafts)}"
