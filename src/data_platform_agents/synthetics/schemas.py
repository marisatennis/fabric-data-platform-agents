"""Scenario brief + scenario spec schemas for the synthetics suite.

Two layers, deliberately separated:

- :class:`ScenarioBrief` — what a human provides (via the wizard's
  question-and-revise loop or a hand-written YAML). Small, forgiving,
  full of defaults.
- :class:`ScenarioSpec` — the SINGLE GROUND TRUTH every artefact derives
  from: cast, source systems + tables, entities/facts/metrics, planted DQ
  issues with exact signatures, decisions, contradictions, and the QUOTE
  BANK. The designer (:mod:`.designer`) expands a brief into a spec; the
  data engine, narrative writers, artefact emitter and checker all consume
  the spec and nothing else.

The quote bank is the trick that makes citation integrity constructive
rather than hoped-for: the spec pre-writes every citable sentence, the
narrative writer must embed each verbatim, and the artefact emitter cites
only quote-bank entries (with timestamps resolved from the *generated*
transcripts, never invented).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..discovery.schemas.common import Severity

# ---------------------------------------------------------------------------
# brief — what the human gives us
# ---------------------------------------------------------------------------

ProductShape = Literal["event_stream", "periodic_snapshot"]

# The planted-issue menu (must match a planter in dq_menu.PLANTERS).
DQKind = Literal[
    "orphan_child_fk",        # event lines reference keys purged from a reference table
    "stale_reference",        # an entity trades in facts but is missing from its master
    "duplicate_natural_key",  # duplicate rows for the same business key
    "null_rate",              # a column is empty on a meaningful share of rows
    "sparse_column",          # a column is mostly empty
    "negative_values",        # a measure goes negative for one scoped entity
    "missing_partition",      # one entity-day of a snapshot is blank
]


class PersonBrief(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    email: str | None = None


class ProductBrief(BaseModel):
    """One data product the fixture must exercise."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    key: str = Field(min_length=1, description="Short id, e.g. 'sales'")
    title: str = Field(min_length=1, description="e.g. 'Sales analytics'")
    shape: ProductShape
    sponsor: str = Field(min_length=1, description="Name of a person in `people`")
    #: Headline metrics in the sponsor's words, e.g. "net revenue ex VAT".
    metrics: list[str] = Field(min_length=1)
    #: One-line success criterion, e.g. "pack on desks by 09:00 Monday".
    success_criterion: str = Field(min_length=1)


class SystemBrief(BaseModel):
    """A source system the client describes."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    key: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_]*$",
                     description="source_system segment for bronze targets")
    name: str = Field(min_length=1)
    vendor: str | None = None
    business_owner: str = Field(min_length=1, description="Name from `people`")
    technical_owner: str = Field(min_length=1, description="Name from `people`")
    refresh_cadence: str = "nightly"
    contains_pii: bool = False


class DQPickBrief(BaseModel):
    """A planted data-quality issue picked from the menu."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    kind: DQKind
    system: str = Field(min_length=1, description="SystemBrief.key it lives in")
    #: Free-text flavour, e.g. "guest checkouts have no customer" — used in
    #: quotes and the catalogue issue text.
    story: str = Field(min_length=1)
    severity: Severity = "medium"


class ScenarioBrief(BaseModel):
    """Everything the wizard collects. Hand-editable YAML; regenerate any
    time — generation is deterministic given (brief, seed)."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    engagement_key: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9-]*$")
    client_name: str = Field(min_length=1)
    sector: str = Field(min_length=1, description="e.g. retail, insurance, health")
    project_name: str = Field(min_length=1)
    start_date: date

    people: list[PersonBrief] = Field(min_length=2)
    products: list[ProductBrief] = Field(min_length=1, max_length=3)
    systems: list[SystemBrief] = Field(min_length=1)
    dq_picks: list[DQPickBrief] = Field(default_factory=list)

    #: How many requirement-vs-requirement contradictions to plant (each
    #: needs two meetings to disagree across, so >=2 meetings are generated).
    contradictions: int = Field(default=1, ge=0, le=3)
    #: Rough row scale of the biggest event table in the sample extract.
    scale_rows: int = Field(default=600, ge=50, le=20000)
    seed: int = 20260101

    email_domain: str | None = Field(
        default=None, description="Defaults to <client-slug>.example.com")

    #: Domain vocabulary the designer weaves through tables, quotes and the
    #: catalogue so fixtures read sector-correct. Keys (all optional):
    #: site, item, actor, event, event_line, level. Retail example:
    #: {site: store, item: product, actor: customer, event: order,
    #:  event_line: order line, level: stock on hand}. Insurance example:
    #: {site: branch, item: policy product, actor: policyholder,
    #:  event: claim, event_line: claim line, level: open reserve}.
    vocab: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_names_resolve(self) -> "ScenarioBrief":
        names = {p.name for p in self.people}
        for prod in self.products:
            if prod.sponsor not in names:
                raise ValueError(f"product {prod.key}: sponsor {prod.sponsor!r} not in people")
        for sys_ in self.systems:
            for owner in (sys_.business_owner, sys_.technical_owner):
                if owner not in names:
                    raise ValueError(f"system {sys_.key}: owner {owner!r} not in people")
        sys_keys = {s.key for s in self.systems}
        for pick in self.dq_picks:
            if pick.system not in sys_keys:
                raise ValueError(f"dq pick {pick.kind}: unknown system {pick.system!r}")
        return self


# ---------------------------------------------------------------------------
# spec — the single ground truth (designer output)
# ---------------------------------------------------------------------------


class ColumnSpec(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str
    #: Generator kind understood by datagen: id_seq | fk | choice | name |
    #: money | int_qty | date | datetime | email | constant | blank
    gen: str
    #: Generator parameters (prefix, choices, fk target 'table.column',
    #: lo/hi, pattern, value, ...).
    params: dict = Field(default_factory=dict)
    nullable: bool = False
    is_key: bool = False


class TableSpec(BaseModel):
    """A physical source table the data engine will emit as CSV."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    system: str
    name: str
    #: reference | event_header | event_line | snapshot | movement
    kind: str
    rows: int = 0
    columns: list[ColumnSpec] = Field(default_factory=list)
    #: kind=snapshot: [entity_fk_col, item_fk_col, date_col, level_col].
    #: kind=event_header: [window_lo_iso, window_hi_iso].
    grain: list[str] = Field(default_factory=list)
    #: Reference tables only: rows the designer pins (known keys it can
    #: scope planted issues to); remaining columns/rows are generated.
    preset_rows: list[dict] = Field(default_factory=list)


class PlantedIssue(BaseModel):
    """A DQ issue with the exact, checkable signature the planter promises.

    ``signature`` is planter-specific (keys, counts, scoped ids) and is what
    the checker asserts against the emitted CSVs — planted issues are
    guaranteed by construction *and* verified, never left to chance.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    dq_id: str = Field(pattern=r"^DQ-\d{3,}$")
    kind: DQKind
    system: str
    table: str
    column: str | None = None
    story: str
    severity: Severity
    signature: dict = Field(default_factory=dict)


class QuoteSpec(BaseModel):
    """One citable sentence. The narrative writer MUST embed ``text``
    verbatim as (part of) a cue by ``speaker`` in ``meeting`` — or a line of
    ``email`` — and the artefact emitter cites nothing that isn't here."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    quote_id: str = Field(pattern=r"^QB-\d{3,}$")
    channel: Literal["meeting", "email"]
    meeting: str | None = None       # meeting key, e.g. 'kickoff'
    email: str | None = None         # email key
    speaker: str
    text: str = Field(min_length=8)
    #: Catalogue item ids this quote supports (UC-/US-/S-/DQ-/M-/NFR-/D-…).
    supports: list[str] = Field(default_factory=list)


class MeetingSpec(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    key: str
    title: str
    meeting_date: date
    attendees: list[str]
    filename: str  # e.g. kickoff-2026-06-16.vtt


class EmailSpec(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    key: str
    subject: str
    sent_date: date
    from_person: str
    to_person: str
    cc: list[str] = Field(default_factory=list)
    message_id: str
    filename: str
    #: Extra non-quote body lines (context), rendered around the quotes.
    context_lines: list[str] = Field(default_factory=list)


class SpecDecision(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    dec_id: str = Field(pattern=r"^D-\d{4,}$")
    title: str
    proposer: str
    approver: str
    approver_role: Literal["technical", "business"]
    date_proposed: date
    date_decided: date
    #: quote ids that constitute the approval evidence
    evidence_quotes: list[str] = Field(min_length=1)
    affects: list[str] = Field(default_factory=list)
    context: str = ""
    consequences: str = ""


class SpecContradiction(BaseModel):
    """Two quotes that disagree; optionally resolved by a decision."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    oq_id: str = Field(pattern=r"^OQ-\d{3,}$")
    question: str
    quote_a: str
    quote_b: str
    resolved_by: str | None = None   # decision id, or None => stays open


class CatalogueItemSpec(BaseModel):
    """Golden-catalogue content the emitter renders. Kept close to the
    discovery catalog schema but flat — the emitter does the final shaping."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    item_id: str
    #: use_case | user_story | source | dq | silver | metric | dimension |
    #: fact | nfr | open_question
    kind: str
    payload: dict = Field(default_factory=dict)
    quote_ids: list[str] = Field(default_factory=list)
    #: Questionnaire answer keys to cite alongside the quotes (Q4.1 (S-1)…).
    q_refs: list[str] = Field(default_factory=list)


class ScenarioSpec(BaseModel):
    """The single ground truth. Deterministic function of (brief, seed)."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    brief: ScenarioBrief
    email_domain: str
    sharepoint_base: str

    meetings: list[MeetingSpec]
    emails: list[EmailSpec]
    quotes: list[QuoteSpec]
    tables: list[TableSpec]
    planted: list[PlantedIssue]
    decisions: list[SpecDecision]
    contradictions: list[SpecContradiction]
    items: list[CatalogueItemSpec]

    #: Intake questionnaire answers keyed by Q-id (rendered verbatim).
    questionnaire_answers: dict[str, str] = Field(default_factory=dict)

    def quote(self, quote_id: str) -> QuoteSpec:
        for q in self.quotes:
            if q.quote_id == quote_id:
                return q
        raise KeyError(quote_id)

    def person(self, name: str) -> PersonBrief:
        for p in self.brief.people:
            if p.name == name:
                return p
        raise KeyError(name)

    def email_for(self, name: str) -> str:
        try:
            p = self.person(name)
        except KeyError:
            # Delivery Partner-side facilitator (not in the client cast)
            return f"{name.lower().replace(' ', '.')}@delivery-partner.co.uk"
        if p.email:
            return p.email
        slug = p.name.lower().replace(" ", ".")
        return f"{slug}@{self.email_domain}"

    @model_validator(mode="after")
    def _check_quote_refs(self) -> "ScenarioSpec":
        qids = {q.quote_id for q in self.quotes}
        mkeys = {m.key for m in self.meetings}
        ekeys = {e.key for e in self.emails}
        for q in self.quotes:
            if q.channel == "meeting" and q.meeting not in mkeys:
                raise ValueError(f"{q.quote_id}: unknown meeting {q.meeting!r}")
            if q.channel == "email" and q.email not in ekeys:
                raise ValueError(f"{q.quote_id}: unknown email {q.email!r}")
        for d in self.decisions:
            missing = set(d.evidence_quotes) - qids
            if missing:
                raise ValueError(f"{d.dec_id}: unknown evidence quotes {missing}")
        for c in self.contradictions:
            for ref in (c.quote_a, c.quote_b):
                if ref not in qids:
                    raise ValueError(f"{c.oq_id}: unknown quote {ref}")
        for item in self.items:
            missing = set(item.quote_ids) - qids
            if missing:
                raise ValueError(f"{item.item_id}: unknown quotes {missing}")
        return self
