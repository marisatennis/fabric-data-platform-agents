"""Extraction-result schemas and the citation-integrity guard (ADO #55682).

The extraction sub-agent reads ONE normalized artifact (transcript / email /
questionnaire) and emits four streams:

  - stated requirements   — explicitly asked for in the artifact
  - implied requirements  — inferred; must carry an inference rationale
  - decisions             — a choice that was made *in the artifact*
  - open questions        — unresolved / needs a human answer

Every emitted item MUST carry a :class:`SourceCitation`. That is enforced
two ways, both in code rather than prompt:

  1. *Structural* — ``citation`` is a required field on every item model, so
     pydantic refuses to build an item without one.
  2. *Integrity* — :func:`verify_citation` checks the citation actually
     resolves against the source artifact: right citation type for the
     artifact, the quoted text genuinely appears in it, the timestamp /
     question-id / message-id genuinely exists. This catches the failure mode
     a required field can't: a *hallucinated* citation that is structurally
     valid but points at something the artifact never said.

The agent in :mod:`.extractor` runs both. Items that fail are not silently
dropped — they are returned in :attr:`ExtractionResult.dropped` with a
reason, or (``strict=True``) raise :class:`GuardViolation`.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Re-exported so callers can ``from .extraction import GuardViolation`` and
# catch both the operational guards and this citation guard with one except.
from ..guards import GuardViolation
from ..normalizers import NormalizedEmail, NormalizedTranscript
from ..schemas import Phase, QuestionnaireResponse, SourceCitation

__all__ = [
    "ArtifactKind",
    "NormalizedArtifact",
    "ExtractedRequirement",
    "ExtractedDecision",
    "ExtractedOpenQuestion",
    "DroppedItem",
    "ExtractionResult",
    "GuardViolation",
    "verify_citation",
]

ArtifactKind = Literal["transcript", "email", "questionnaire"]

# A normalized artifact is one of the three the normalizers produce.
NormalizedArtifact = NormalizedTranscript | NormalizedEmail | QuestionnaireResponse


# =============================================================================
# Emitted-item models — every one carries a mandatory SourceCitation
# =============================================================================


class _ExtractedItem(BaseModel):
    """Common envelope for an extracted item.

    ``id`` is a local-to-this-run identifier (e.g. ``REQ-1``) the downstream
    catalog maintainer rewrites to a catalog ID; it is *not* stable across
    runs. ``confidence`` is the agent's self-reported 0..1 confidence —
    advisory only, used to triage the manual review, never to auto-approve.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: str = Field(min_length=1)
    citation: SourceCitation
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class ExtractedRequirement(_ExtractedItem):
    """A stated or implied requirement.

    ``inference_rationale`` is required-by-convention for implied
    requirements (the extractor must say *why* it inferred this) and left
    empty for stated ones; enforcement of that lives in the agent, not here,
    so the model stays reusable for both streams.
    """

    text: str = Field(min_length=1)
    inference_rationale: str | None = None
    suggested_phase: Phase | None = None
    suggested_owner_role: str | None = None


class ExtractedDecision(_ExtractedItem):
    """A decision that was made within the artifact (not one we are making)."""

    summary: str = Field(min_length=1)
    options_considered: list[str] = Field(default_factory=list)
    chosen: str | None = None
    decided_by: str | None = Field(
        default=None, description="Name/role of who made the call, if attributable"
    )


class ExtractedOpenQuestion(_ExtractedItem):
    """An unresolved question surfaced by the artifact."""

    question: str = Field(min_length=1)
    blocking: bool = Field(
        default=False, description="True if downstream design cannot proceed without it"
    )
    suggested_phase: Phase | None = None


StructuralSection = Literal[
    "sources", "data_quality_findings", "silver_entities", "facts",
    "dimensions", "metrics", "nfrs",
]


class ExtractedCatalogItem(_ExtractedItem):
    """A cited, typed structural catalogue candidate.

    ``payload`` is validated against the concrete catalogue schema at the
    deterministic merge boundary. Keeping the evidence envelope separate is
    important for facts, whose catalogue representation has no ``source``
    field of its own.
    """

    section: StructuralSection
    payload: dict[str, Any]

    @field_validator("section", mode="before")
    @classmethod
    def _normalize_section(cls, value: object) -> object:
        aliases = {
            "source": "sources", "data_quality": "data_quality_findings",
            "data_quality_finding": "data_quality_findings",
            "silver_entity": "silver_entities", "fact": "facts",
            "dimension": "dimensions", "metric": "metrics", "nfr": "nfrs",
        }
        return aliases.get(str(value), value)


class DroppedItem(BaseModel):
    """An item the agent produced but the guard refused to emit.

    Kept (not silently discarded) so a reviewer can see what was lost and
    why — a hallucinated citation is itself a signal worth surfacing.
    """

    model_config = ConfigDict(extra="ignore")

    stream: Literal["stated", "implied", "decision", "open_question", "catalog_item"]
    reason: str
    raw: dict = Field(default_factory=dict)


class ExtractionResult(BaseModel):
    """Everything the extractor produced from one artifact."""

    model_config = ConfigDict(extra="ignore")

    engagement_id: str = Field(min_length=1)
    artifact_kind: ArtifactKind
    artifact_ref: str = Field(
        min_length=1,
        description="SharePoint URL (transcript/email) or filename (questionnaire) — the anchor citations resolve against",
    )

    stated_requirements: list[ExtractedRequirement] = Field(default_factory=list)
    implied_requirements: list[ExtractedRequirement] = Field(default_factory=list)
    decisions: list[ExtractedDecision] = Field(default_factory=list)
    open_questions: list[ExtractedOpenQuestion] = Field(default_factory=list)
    catalog_items: list[ExtractedCatalogItem] = Field(default_factory=list)

    dropped: list[DroppedItem] = Field(default_factory=list)

    # Reproducibility metadata — mirrors what WriteMetadataPolicy will demand
    # when the catalog maintainer persists anything derived from this result.
    prompt_version: str = Field(min_length=1)
    model: str = Field(min_length=1)

    @property
    def emitted_count(self) -> int:
        return (
            len(self.stated_requirements)
            + len(self.implied_requirements)
            + len(self.decisions)
            + len(self.open_questions)
            + len(self.catalog_items)
        )


# =============================================================================
# Citation-integrity guard
# =============================================================================


_WS_RE = re.compile(r"\s+")


def _norm(text: str) -> str:
    """Collapse whitespace and casefold — for forgiving substring matching.

    The LLM rarely reproduces a quote with byte-perfect whitespace; we want
    to accept ``"by month  end"`` against ``"by month-end"`` … no, hyphens we
    keep (they're semantic), but runs of spaces/newlines/tabs we don't.
    """
    return _WS_RE.sub(" ", text).strip().casefold()


def _strip_ms(timestamp: str) -> str:
    """``00:01:23.450`` -> ``00:01:23``. Compare at second granularity."""
    return timestamp.split(".", 1)[0]


def verify_citation(
    citation: SourceCitation,
    artifact: NormalizedArtifact,
    *,
    artifact_ref: str,
) -> str | None:
    """Check that ``citation`` resolves against ``artifact``.

    Returns ``None`` if the citation is valid, otherwise a human-readable
    reason string explaining why it was rejected. Never raises — the caller
    decides whether a rejection drops the item or aborts the run.

    Checks, per artifact type:

    - **transcript**: citation must be a transcript citation; its
      ``sharepoint_url`` must match the artifact ref; the verbatim ``quote``
      must appear inside a single transcript turn; and the cited
      ``timestamp`` (to the second) must match that same turn's start. The
      timestamp/turn binding is what stops the model citing a real quote
      under a fabricated timestamp.
    - **email**: transcript-or-email mismatch is rejected; ``message_id``
      must equal the artifact's; ``quote`` must appear in the subject or body.
    - **questionnaire**: ``ref`` (the Q-id) must be a question that exists in
      the response's answers.

    Known v1 limitation: a transcript quote that legitimately spans two turns
    won't match a single turn and will be rejected. The extractor prompt tells
    the model to cite one turn per item; multi-turn evidence should be split
    into multiple items. Surfaced as a dropped item, not a silent loss.
    """
    if isinstance(artifact, NormalizedTranscript):
        return _verify_transcript(citation, artifact, artifact_ref)
    if isinstance(artifact, NormalizedEmail):
        return _verify_email(citation, artifact)
    if isinstance(artifact, QuestionnaireResponse):
        return _verify_questionnaire(citation, artifact)
    return f"unsupported artifact type: {type(artifact).__name__}"


def _verify_transcript(
    citation: SourceCitation, artifact: NormalizedTranscript, artifact_ref: str
) -> str | None:
    if citation.type != "transcript":
        return f"transcript artifact requires a transcript citation, got {citation.type!r}"
    if citation.sharepoint_url != artifact_ref:
        return (
            f"citation sharepoint_url {citation.sharepoint_url!r} does not match "
            f"the artifact ref {artifact_ref!r}"
        )
    needle = _norm(citation.quote)
    if not needle:
        return "empty quote"
    cited_ts = _strip_ms(citation.timestamp)
    quote_seen_elsewhere = False
    for turn in artifact.turns:
        if needle in _norm(turn.text):
            if _strip_ms(turn.start) == cited_ts:
                return None  # quote and timestamp agree — valid
            quote_seen_elsewhere = True
    if quote_seen_elsewhere:
        return (
            f"quote found in transcript but not at cited timestamp {citation.timestamp!r} "
            f"(possible fabricated/loose timestamp, or a quote spanning turns)"
        )
    return f"quote not found in transcript: {citation.quote[:60]!r}"


def _verify_email(citation: SourceCitation, artifact: NormalizedEmail) -> str | None:
    if citation.type != "email":
        return f"email artifact requires an email citation, got {citation.type!r}"
    if citation.message_id != artifact.message_id:
        return (
            f"citation message_id {citation.message_id!r} does not match the "
            f"artifact's {artifact.message_id!r}"
        )
    needle = _norm(citation.quote)
    if not needle:
        return "empty quote"
    haystack = _norm(f"{artifact.subject or ''} {artifact.body_text}")
    if needle in haystack:
        return None
    return f"quote not found in email body/subject: {citation.quote[:60]!r}"


def _verify_questionnaire(
    citation: SourceCitation, artifact: QuestionnaireResponse
) -> str | None:
    if citation.type != "questionnaire":
        return f"questionnaire artifact requires a questionnaire citation, got {citation.type!r}"
    # A questionnaire citation is just the Q-id: answers are keyed by id, so a
    # valid id deterministically points at its answer — there is no free-text
    # quote to fabricate (QuestionnaireCitation has no quote field). Confirming
    # the id exists is the whole integrity check.
    if citation.ref not in artifact.answers:
        return f"cited question id {citation.ref!r} is not present in the questionnaire response"
    return None
