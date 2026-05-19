"""Common types shared across discovery schemas.

Defines Owner (a named person + role + email), SourceCitation (a discriminated
union of questionnaire / transcript / email references), and the enum literal
types used for status, phase, severity, and approval methods.

The discriminator on SourceCitation is `type`. The discriminator on
ApprovalEvidence (defined in .decision) is also `type` for symmetry.
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# Plain regex on str rather than EmailStr — avoids the email-validator runtime
# dep without losing field-level validation. The regex is intentionally loose
# (RFC-5322 is a tar-pit); we only need to catch typos at write time.
_EMAIL_RE = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
Email = Annotated[str, StringConstraints(pattern=_EMAIL_RE)]

# ----- enum literals (used across catalog/decision/signoff) ---------------

Phase = Literal[
    "use_case",
    "data_custodians",
    "sources_quality",
    "design_refinement",
    "locked",
]

CatalogStatus = Literal["draft", "in-review", "approved"]

ItemStatus = Literal["draft", "confirmed", "approved"]

OpenQuestionStatus = Literal["open", "resolved", "deferred"]

Severity = Literal["low", "medium", "high", "critical"]

DataClassification = Literal["public", "internal", "confidential", "restricted"]

SCDType = Literal["none", "scd1", "scd2", "scd6"]

DataQualityStatus = Literal["open", "remediated", "accepted-risk", "wontfix"]

ApprovalMethod = Literal[
    "wet-signature",
    "docusign",
    "adobe-sign",
    "countersigned-email",
    "meeting-confirmation",
]


# ----- owner --------------------------------------------------------------


class Owner(BaseModel):
    """A named person responsible for something in the catalog.

    Used for use-case sponsors, user-story owners, data owners, metric owners,
    decision proposers / approvers, etc. Email is required when the role
    indicates approval authority (validated at the call site, not here, since
    we don't know from this object alone whether it's an approver).
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    email: Email | None = None


# ----- source citations (discriminated union) -----------------------------


class _CitationBase(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class QuestionnaireCitation(_CitationBase):
    """Citation to a question in the intake questionnaire response."""

    type: Literal["questionnaire"] = "questionnaire"
    ref: str = Field(min_length=1, description="Question ID, e.g. 'Q4.7' or 'Q4.x (S-1)'")


class TranscriptCitation(_CitationBase):
    """Citation to a turn in a meeting transcript stored in SharePoint."""

    type: Literal["transcript"] = "transcript"
    sharepoint_url: str = Field(min_length=1)
    timestamp: str = Field(min_length=1, description="HH:MM:SS within the recording")
    quote: str = Field(min_length=1, description="Verbatim quote — the proof")


class EmailCitation(_CitationBase):
    """Citation to a specific email (by RFC-5322 Message-ID)."""

    type: Literal["email"] = "email"
    message_id: str = Field(min_length=1)
    sharepoint_url: str | None = None
    quote: str = Field(min_length=1)


class ReferenceCitation(_CitationBase):
    """Citation to a client-supplied reference document (data dictionary,
    ERD, architecture diagram, schema dump). Use when extracting catalog
    content from one of the docs in ``06-references/`` rather than a
    transcript or email — e.g. mapping a business term to its canonical
    field name from the client's data dictionary."""

    type: Literal["reference"] = "reference"
    document_id: str = Field(
        min_length=1, description="Filename stem of the doc under 06-references/"
    )
    section: str | None = Field(
        default=None,
        description="Page number, heading, sheet name, or CSV row — caller chooses",
    )
    quote: str = Field(min_length=1)


SourceCitation = Annotated[
    Union[
        QuestionnaireCitation,
        TranscriptCitation,
        EmailCitation,
        ReferenceCitation,
    ],
    Field(discriminator="type"),
]
"""Discriminated union of citation forms. Use this type wherever the catalog
asks for a source citation."""
