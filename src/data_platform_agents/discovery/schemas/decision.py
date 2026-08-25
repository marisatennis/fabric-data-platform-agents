"""Decision record (ADR) schema.

Mirrors templates/engagement/03-decisions/decision-record-template.md.
Top-level model is DecisionRecord. ApprovalEvidence is a discriminated union
of email / meeting / signed-doc forms — all first-class per the design.

Hard invariant: status='approved' MUST have ≥1 approval_evidence entry AND
a date_decided. This is the field that wins disputes 18 months later, so the
schema refuses to let a decision call itself approved without proof.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal, Self, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import ApprovalMethod, Email, Owner

DecisionStatus = Literal["proposed", "approved", "rejected", "superseded"]


# ----- approval evidence (discriminated union) ----------------------------


class _EvidenceBase(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class EmailEvidence(_EvidenceBase):
    """Approval given by email reply.

    Note: `from_` carries alias `from` so the serialized YAML/JSON uses the
    natural key (Python forbids `from` as an attribute name). Both names work
    for construction thanks to populate_by_name.
    """

    model_config = ConfigDict(
        extra="ignore",
        str_strip_whitespace=True,
        populate_by_name=True,
    )

    type: Literal["email"] = "email"
    message_id: str = Field(min_length=1)
    subject: str | None = None
    from_: Email = Field(alias="from")
    received_at: datetime
    sharepoint_url: str | None = None
    quote: str = Field(min_length=1, description="The sentence that constitutes approval")


class MeetingEvidence(_EvidenceBase):
    """Approval given verbally in a meeting. The quote + timestamp is the
    proof — meeting recording must be retrievable via the SharePoint URL."""

    type: Literal["meeting"] = "meeting"
    meeting_id: str = Field(min_length=1)
    sharepoint_url: str | None = None
    timestamp: str = Field(min_length=1, description="HH:MM:SS within the recording")
    speaker: str = Field(min_length=1)
    quote: str = Field(min_length=1)


class SignedDocEvidence(_EvidenceBase):
    """Approval captured in a sign-off pack. Use when the decision is locked
    in by a phase sign-off rather than a standalone email/meeting."""

    type: Literal["signed-doc"] = "signed-doc"
    signoff_id: str = Field(min_length=1)
    signer: str = Field(min_length=1)
    method: ApprovalMethod
    signed_at: date
    evidence_ref: str = Field(min_length=1, description="Path under 04-evidence/")


class TeamsCardEvidence(_EvidenceBase):
    """Approval given by clicking Approve on a Teams adaptive card. First-class
    evidence (per design) — the approver's Teams identity (AAD) + the time of
    the click + the decision the card was about are the proof."""

    type: Literal["teams-card"] = "teams-card"
    approver_aad_id: str = Field(min_length=1, description="AAD object id of the clicker")
    approver_name: str = Field(min_length=1)
    approver_email: Email | None = None
    responded_at: datetime
    conversation_id: str | None = Field(
        default=None, description="Teams conversation/thread the card was posted in")
    card_prompt: str = Field(min_length=1, description="The decision text the card asked them to approve")


ApprovalEvidence = Annotated[
    Union[EmailEvidence, MeetingEvidence, SignedDocEvidence, TeamsCardEvidence],
    Field(discriminator="type"),
]
"""Discriminated union of the approval-evidence forms (email / meeting /
signed-doc / Teams adaptive card)."""


# ----- decision record ----------------------------------------------------


class DecisionApprover(BaseModel):
    """The named approver on a decision record. Email is required because
    approval evidence needs to be attributable."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    role: Literal["technical", "business"]
    email: Email


class DecisionRecord(BaseModel):
    """A single ADR. Body sections (context, options, rationale, consequences)
    are prose for humans — not modelled here; the schema covers the
    frontmatter fields that the agent and the guards layer reason over.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    # Identity
    id: str = Field(pattern=r"^D-\d{4,}$")
    title: str = Field(min_length=1)
    template_version: str

    # Lifecycle
    status: DecisionStatus = "proposed"
    date_proposed: date
    date_decided: date | None = None
    supersedes: str | None = Field(default=None, pattern=r"^D-\d{4,}$")
    superseded_by: str | None = Field(default=None, pattern=r"^D-\d{4,}$")

    # People
    proposer: Owner
    approver: DecisionApprover

    # Linkage
    affects_requirements: list[str] = Field(default_factory=list)
    affects_sources: list[str] = Field(default_factory=list)

    # Evidence
    approval_evidence: list[ApprovalEvidence] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_approved_has_evidence(self) -> Self:
        if self.status != "approved":
            return self
        if not self.approval_evidence:
            raise ValueError(
                f"Decision {self.id} cannot be 'approved' with no approval_evidence"
            )
        if self.date_decided is None:
            raise ValueError(
                f"Decision {self.id} cannot be 'approved' without date_decided"
            )
        return self

    @model_validator(mode="after")
    def _check_dates_consistent(self) -> Self:
        if self.date_decided and self.date_decided < self.date_proposed:
            raise ValueError(
                f"Decision {self.id}: date_decided ({self.date_decided}) "
                f"is before date_proposed ({self.date_proposed})"
            )
        return self

    @model_validator(mode="after")
    def _check_supersede_consistency(self) -> Self:
        if self.supersedes == self.id:
            raise ValueError(f"Decision {self.id} cannot supersede itself")
        if self.superseded_by == self.id:
            raise ValueError(f"Decision {self.id} cannot be superseded by itself")
        if self.status == "superseded" and not self.superseded_by:
            raise ValueError(
                f"Decision {self.id} has status='superseded' but no superseded_by ID"
            )
        return self
