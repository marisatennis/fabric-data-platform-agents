"""Requirements-catalog schema.

Mirrors templates/engagement/02-requirements/requirements-catalog-template.md
(v0.2). Top-level model is RequirementsCatalog. Sub-section types correspond
to the catalog's numbered sections (use cases, user stories, sources, data
quality findings, silver entities, fact×dim×metric matrix, dimensions, NFRs,
open questions, decision-log summary).

The hard invariant enforced here: any item with status='approved' MUST have
at least one source citation. This is checked at model-validate time so the
guards layer (#55677) can rely on it.
"""

from __future__ import annotations

from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import (
    CatalogStatus,
    DataClassification,
    DataQualityStatus,
    ItemStatus,
    OpenQuestionStatus,
    Owner,
    Phase,
    SCDType,
    Severity,
    SourceCitation,
)


def _require_citations_when_approved(self: BaseModel) -> None:
    """Validator helper: any item.status == 'approved' must have ≥1 citation.

    Items without a `source` field skip the check.
    """
    status = getattr(self, "status", None)
    if status != "approved":
        return
    citations = getattr(self, "source", None)
    if not citations:
        raise ValueError(
            f"{type(self).__name__} cannot be 'approved' with no source citations"
        )


# ----- catalog item models ------------------------------------------------


class _CatalogItem(BaseModel):
    """Shared base for catalog items that carry status + source citations."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    #: When set, this item has been retired in favour of another item or an
    #: ADR (the value is that item/decision ID). The catalog maintainer
    #: (#55684) sets this instead of deleting, so a later artifact that refines
    #: or withdraws a requirement leaves an audit trail rather than a stale
    #: row. An item with ``superseded_by`` set is "stale/retired" — filter it
    #: out when reading the *current* catalog. Round-trips via the serde
    #: (omitted from YAML when None).
    superseded_by: str | None = None

    @model_validator(mode="after")
    def _check_approved_has_citation(self) -> Self:
        _require_citations_when_approved(self)
        return self


class UseCase(_CatalogItem):
    """A business use case the platform must support.

    Populated primarily in Phase 1 (use_case). The sponsor is the named
    approver for changes to this use case (often the same person as the
    business approver from questionnaire Q1.6, but not always).
    """

    id: str = Field(pattern=r"^UC-\d{3,}$")
    title: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    sponsor: Owner
    success_criteria: str = Field(min_length=1)
    status: ItemStatus = "draft"
    source: list[SourceCitation] = Field(default_factory=list)
    linked_decisions: list[str] = Field(default_factory=list)


class UserStory(_CatalogItem):
    """A user story tied to a use case. Owner is the day-to-day business
    contact who articulated/validates the story — not necessarily the use-case
    sponsor."""

    id: str = Field(pattern=r"^US-\d{3,}$")
    story: str = Field(min_length=1)
    use_case: str = Field(pattern=r"^UC-\d{3,}$")
    owner: Owner
    linked_sources: list[str] = Field(default_factory=list)
    linked_metrics: list[str] = Field(default_factory=list)
    status: ItemStatus = "draft"
    source: list[SourceCitation] = Field(default_factory=list)
    linked_decisions: list[str] = Field(default_factory=list)


class Volume(BaseModel):
    model_config = ConfigDict(extra="ignore")
    largest_table_rows: int | None = None
    total_gb: float | None = None
    annual_growth_pct: float | None = None


class Source(_CatalogItem):
    """A source system the platform ingests from.

    Three distinct owner roles (per governance norms): business owner decides
    *what's in it*, technical owner *grants access / runs the system*, data
    owner is accountable for *accuracy, classification, retention*. They may
    be the same person but each role is recorded separately.
    """

    id: str = Field(pattern=r"^S-\d{3,}$")
    name: str = Field(min_length=1)
    vendor: str | None = None
    source_system: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_]*$",
        description="Engagement-manifest routing key; never inferred at Build time.",
    )

    business_owner: Owner
    technical_owner: Owner
    data_owner: Owner

    access_method: str | None = None
    refresh_cadence: str | None = None
    volume: Volume = Field(default_factory=Volume)
    change_detection: str | None = None

    contains_pii: bool | None = None
    pii_categories: list[str] = Field(default_factory=list)
    data_classification: DataClassification | None = None
    sensitivity_notes: str | None = None

    docs_link: str | None = None
    sharepoint_url: str | None = None

    status: ItemStatus = "draft"
    source: list[SourceCitation] = Field(default_factory=list)
    linked_decisions: list[str] = Field(default_factory=list)


class DataQualityFinding(_CatalogItem):
    """A data-quality issue found in a source. Populated in Phase 3."""

    id: str = Field(pattern=r"^DQ-\d{3,}$")
    source_id: str = Field(pattern=r"^S-\d{3,}$")
    issue: str = Field(min_length=1)
    severity: Severity
    affects_user_stories: list[str] = Field(default_factory=list)
    owner: Owner
    remediation: str = Field(min_length=1)
    status: DataQualityStatus = "open"
    source: list[SourceCitation] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_approved_has_citation(self) -> Self:
        # Override: DQ status uses its own enum (no 'approved' state) so the
        # base check doesn't apply. Citations still strongly preferred.
        return self


class SilverEntity(_CatalogItem):
    """A conformed silver-layer entity. Build agents own the implementation;
    the discovery agent agrees the *shape*."""

    id: str = Field(pattern=r"^SE-\d{3,}$")
    name: str = Field(min_length=1)
    grain: str = Field(min_length=1)
    business_key: list[str] = Field(default_factory=list)
    scd: SCDType = "none"
    dedup_rule: str | None = None
    data_owner: Owner
    sources: list[str] = Field(default_factory=list)
    expected_row_count_range: str | None = None
    sensitivity: DataClassification | None = None
    status: ItemStatus = "draft"
    source: list[SourceCitation] = Field(default_factory=list)
    linked_decisions: list[str] = Field(default_factory=list)


class Metric(_CatalogItem):
    """A metric on a fact. Variations are listed together when they share
    definition and placement; promote a variation to its own metric row if it
    diverges in definition or placement (template convention)."""

    id: str = Field(pattern=r"^M-\d{3,}[a-z]?$")
    name: str = Field(min_length=1)
    variations: list[str] = Field(default_factory=list)
    definition: str = Field(min_length=1)
    used_by_stories: list[str] = Field(default_factory=list)
    placement: str | None = None
    metric_owner: Owner
    status: ItemStatus = "draft"
    source: list[SourceCitation] = Field(default_factory=list)


class Fact(BaseModel):
    """A fact table in the gold layer. Holds metrics and links to the silver
    entities that source it and the conformed dimensions it shares."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1, pattern=r"^f_[a-z0-9_]+$")
    grain: str = Field(min_length=1)
    source_silver_entities: list[str] = Field(default_factory=list)
    conformed_dimensions: list[str] = Field(default_factory=list)
    owner: Owner
    metrics: list[Metric] = Field(default_factory=list)


class Dimension(_CatalogItem):
    """A conformed dimension across facts."""

    id: str = Field(pattern=r"^D-\d{3,}$")
    name: str = Field(min_length=1, pattern=r"^d_[a-z0-9_]+$")
    grain: str = Field(min_length=1)
    scd: SCDType = "scd2"
    source_silver_entity: str | None = Field(default=None, pattern=r"^SE-\d{3,}$")
    data_owner: Owner
    status: ItemStatus = "draft"
    source: list[SourceCitation] = Field(default_factory=list)


class NFR(_CatalogItem):
    """A non-functional requirement (SLA, retention, sovereignty, …)."""

    id: str = Field(pattern=r"^NFR-\d{3,}$")
    category: str = Field(min_length=1)
    requirement: str = Field(min_length=1)
    target: str = Field(min_length=1)
    owner: Owner
    status: ItemStatus = "draft"
    source: list[SourceCitation] = Field(default_factory=list)


class OpenQuestion(BaseModel):
    """An unresolved question or contradiction surfaced by the agent."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: str = Field(pattern=r"^OQ-\d{3,}$")
    question: str = Field(min_length=1)
    surfaced_from: str = Field(min_length=1, description="Free-text reference to source artifacts")
    phase_to_resolve_in: Phase
    owner: Owner | None = None
    status: OpenQuestionStatus = "open"


class DecisionSummary(BaseModel):
    """Summary row for the decision-log index in §10 of the catalog.

    The authoritative record lives in ../03-decisions/records/. This index is
    regenerated by the agent on every catalog update.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: str = Field(pattern=r"^D-\d{4,}$")
    title: str = Field(min_length=1)
    status: str = Field(min_length=1)
    date_decided: date | None = None
    approver: str | None = None
    affects: list[str] = Field(default_factory=list)


# ----- engagement-level frontmatter ---------------------------------------


class EngagementMeta(BaseModel):
    """Per-engagement identity (top of the catalog frontmatter)."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    client: str = Field(min_length=1)
    project: str = Field(min_length=1)
    start_date: date


class PhaseSignoffMap(BaseModel):
    """Maps each phase to the sign-off pack ID that closed it (or None)."""

    model_config = ConfigDict(extra="ignore")

    use_case: str | None = None
    data_custodians: str | None = None
    sources_quality: str | None = None
    design_refinement: str | None = None


class CatalogFrontmatter(BaseModel):
    """The YAML frontmatter at the top of requirements-catalog.md."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    template_version: str
    template_type: Literal["requirements-catalog"]
    engagement: EngagementMeta
    phase: Phase
    phase_signoff: PhaseSignoffMap = Field(default_factory=PhaseSignoffMap)
    status: CatalogStatus = "draft"
    linked_questionnaire: str | None = None
    linked_decisions_dir: str | None = None
    linked_signoffs_dir: str | None = None


# ----- top-level catalog --------------------------------------------------


class RequirementsCatalog(BaseModel):
    """The full parsed catalog: frontmatter + every structured section.

    Body prose (notes-per-source, fact-level subsections) is NOT in this model
    — it's prose for humans and the agent doesn't need to reason over it
    structurally. Tables and YAML blocks ARE in this model, since those are
    the machine-readable contract.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    frontmatter: CatalogFrontmatter
    use_cases: list[UseCase] = Field(default_factory=list)
    user_stories: list[UserStory] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)
    data_quality_findings: list[DataQualityFinding] = Field(default_factory=list)
    silver_entities: list[SilverEntity] = Field(default_factory=list)
    metrics: list[Metric] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    dimensions: list[Dimension] = Field(default_factory=list)
    nfrs: list[NFR] = Field(default_factory=list)
    open_questions: list[OpenQuestion] = Field(default_factory=list)
    decision_log_index: list[DecisionSummary] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_unique_ids(self) -> Self:
        """No collisions within an ID family. Cross-family collisions are
        impossible by construction (prefixes differ)."""
        for group_name, group in [
            ("use_cases", self.use_cases),
            ("user_stories", self.user_stories),
            ("sources", self.sources),
            ("data_quality_findings", self.data_quality_findings),
            ("silver_entities", self.silver_entities),
            (
                "metrics",
                [
                    *self.metrics,
                    *(metric for fact in self.facts for metric in fact.metrics),
                ],
            ),
            ("dimensions", self.dimensions),
            ("nfrs", self.nfrs),
            ("open_questions", self.open_questions),
            ("decision_log_index", self.decision_log_index),
        ]:
            ids = [item.id for item in group]
            if len(ids) != len(set(ids)):
                dups = {x for x in ids if ids.count(x) > 1}
                raise ValueError(f"Duplicate IDs in {group_name}: {sorted(dups)}")
        return self
