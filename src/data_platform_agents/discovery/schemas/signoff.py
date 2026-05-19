"""Sign-off pack schema.

Mirrors templates/engagement/05-signoffs/signoff-pack-template.md. A pack is
generated at the close of each discovery phase, aggregates everything
approved in that phase, and is signed by the named approvers. Once signed,
the covered items are locked — subsequent changes need a delta sign-off.

Hard invariants:
  - status='signed' requires every signer.signed_at to be populated.
  - status='partially-signed' requires at least one signer.signed_at populated.
  - status='signed' requires date_signed to be populated.
"""

from __future__ import annotations

from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import ApprovalMethod, Email, Phase

SignOffStatus = Literal["draft", "issued", "partially-signed", "signed", "rejected"]


class Signer(BaseModel):
    """A named approver on a sign-off pack. Mirrors a row in the frontmatter
    `signers` list."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    role: Literal["Business approver", "Technical approver"]
    email: Email
    signed_at: date | None = None
    method: ApprovalMethod | None = None
    evidence_ref: str | None = Field(
        default=None, description="Path under ../04-evidence/signoffs/"
    )

    @model_validator(mode="after")
    def _signed_requires_method(self) -> Self:
        if self.signed_at and not self.method:
            raise ValueError(
                f"Signer {self.name}: signed_at is set but method is missing"
            )
        return self


class SignOffCovers(BaseModel):
    """The scope of a sign-off pack: which catalog/decision items it locks
    in. All ID lists; the renderer joins these against the catalog to
    populate §2 of the pack."""

    model_config = ConfigDict(extra="ignore")

    use_cases: list[str] = Field(default_factory=list)
    user_stories: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    data_quality_findings: list[str] = Field(default_factory=list)
    silver_entities: list[str] = Field(default_factory=list)
    facts: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    nfrs: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not any(
            [
                self.use_cases,
                self.user_stories,
                self.sources,
                self.data_quality_findings,
                self.silver_entities,
                self.facts,
                self.metrics,
                self.dimensions,
                self.nfrs,
                self.decisions,
            ]
        )


class SignOffPack(BaseModel):
    """A phase sign-off pack. Frontmatter-shaped — body prose lives in the
    rendered Markdown / PDF and is not modelled here."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    template_version: str
    template_type: Literal["phase-signoff-pack"]
    signoff_id: str = Field(min_length=1)
    phase: Phase
    date_generated: date
    date_issued: date | None = None
    date_signed: date | None = None
    status: SignOffStatus = "draft"
    signers: list[Signer] = Field(min_length=1, max_length=10)
    covers: SignOffCovers = Field(default_factory=SignOffCovers)

    @model_validator(mode="after")
    def _check_status_consistent(self) -> Self:
        signed_count = sum(1 for s in self.signers if s.signed_at is not None)
        total = len(self.signers)

        if self.status == "signed":
            if signed_count != total:
                raise ValueError(
                    f"SignOff {self.signoff_id}: status='signed' but "
                    f"{signed_count}/{total} signers have signed_at"
                )
            if self.date_signed is None:
                raise ValueError(
                    f"SignOff {self.signoff_id}: status='signed' requires date_signed"
                )
        elif self.status == "partially-signed":
            if signed_count == 0:
                raise ValueError(
                    f"SignOff {self.signoff_id}: status='partially-signed' but no "
                    f"signers have signed_at"
                )
            if signed_count == total:
                raise ValueError(
                    f"SignOff {self.signoff_id}: all signers have signed_at — "
                    f"status should be 'signed', not 'partially-signed'"
                )

        return self

    @model_validator(mode="after")
    def _check_covers_not_empty_when_issued(self) -> Self:
        if self.status != "draft" and self.covers.is_empty():
            raise ValueError(
                f"SignOff {self.signoff_id}: status='{self.status}' but covers is empty"
            )
        return self
