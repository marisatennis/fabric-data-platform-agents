"""The mapping contract — the typed seam between modelling and build (#58347).

## Why this exists

Today modelling *renders markdown* and build *re-parses that markdown with an
LLM* back into an untyped ``{fields, errors}`` dict. The two suites disagree on
the artifact they share, and the disagreement is invisible until a build fails
three stages downstream:

- silver design docs carry no Field Mapping table, so ``MappingParser`` rejects
  them outright ("Empty mapping spec") — Kingsway finding A4;
- a fact's join information lives in a prose ``#### Join Graph`` section the
  parser doesn't read, so every multi-source fact compiles to empty joins —
  finding A4b;
- because every build re-interprets prose, the same doc yields different YAML
  run to run — part of finding C5.

A prose artifact with a fixed meaning should not be prose. ``MappingSpec`` is
that meaning made explicit: a validated, structured contract the Mapper emits
and the build suite consumes directly. The human-readable ``.md`` is *rendered
from* the spec (see ``render.py``), so consultants keep their reviewable
deliverable while the machine reads structure, not paragraphs. A spec that
can't be built fails at emit time — where a reviewer sees it — not after a
workspace has been leased and a notebook run.

## The optionality principle (Maria's ask)

The schema carries the *stable* shape every table needs, with genuinely
optional parts as optional fields (watermark, partition, SCD2, join graph).
Anything a table needs that the schema does NOT model goes in a declared
:class:`CustomBlock` that must state *why* it is bespoke — so an ad-hoc
construct is visible and reviewable, never smuggled through as free text.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing_extensions import Self

from ...discovery.schemas.common import SCDType

Layer = Literal["silver", "gold"]
TargetKind = Literal["dimension", "fact", "silver_entity"]

#: How a field participates. Mirrors ``LogicalColumn.key`` but is the
#: build-facing vocabulary, so the two never silently diverge — the mapper
#: translates one to the other in exactly one place.
FieldRole = Literal[
    "surrogate",   # generated surrogate PK (md5 of the natural key)
    "natural",     # business key carried from the source
    "foreign",     # FK to a conformed dimension
    "attribute",   # plain descriptive column
    "measure",     # additive/semi-additive numeric fact column
    "grain",       # part of the declared grain (e.g. a snapshot date)
    "scd2",        # SCD2 bookkeeping (Valid_From / Valid_To / Is_Current)
    "watermark",   # incremental-load high-water column
]

#: Deterministic stage kinds. The build suite validates each against the engine
#: **capability manifest** (#58378) before running — an unregistered kind is a
#: hard error, not a silent no-op (finding D7). Kept as a plain str, not a
#: closed Literal, precisely so the manifest is the single source of truth for
#: what is buildable rather than this enum drifting from the engine.
StageKind = str


class FieldMapping(BaseModel):
    """One target column and where it comes from.

    This is the row the old markdown Field Mapping table encoded as pipes.
    Making it a model is the whole point: ``source_fields`` is a list (a target
    can consolidate several source columns), ``default`` is a real optional
    value not a ``"—"`` placeholder the parser had to special-case, and
    ``references`` carries a fact's FK target so the join can be derived rather
    than re-guessed.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    target_field: str = Field(min_length=1)
    source_fields: list[str] = Field(
        default_factory=list,
        description="Physical source column(s). Empty only for a generated "
                    "column (a surrogate key, or a literal) — see `generated`.")
    data_type: str = Field(min_length=1)
    role: FieldRole = "attribute"
    nullable: bool = True
    default: str | None = None
    #: ``"<entity>.<column>"`` this FK points at. Required when role=foreign,
    #: forbidden otherwise — that invariant is what closes A4b: the join keys
    #: are declared on the field, not left implicit in a prose graph.
    references: str | None = None
    #: A generated column has no source (surrogate key, literal). The
    #: expression is engine-vocabulary (e.g. ``md5(natural_key)``), and its
    #: presence is checked against `source_fields` below.
    generated: str | None = None
    partition: bool = False
    #: Cross-links a data-quality finding, e.g. ``"DQ-003"``.
    dq_flag: str | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _role_invariants(self) -> Self:
        if self.role == "foreign" and not self.references:
            raise ValueError(
                f"field {self.target_field!r} has role 'foreign' but no "
                f"`references` — a foreign key must declare its target so the "
                f"join can be built (Kingsway A4b)")
        if self.role != "foreign" and self.references:
            raise ValueError(
                f"field {self.target_field!r} sets `references` but role is "
                f"{self.role!r}, not 'foreign'")
        if not self.source_fields and not self.generated:
            raise ValueError(
                f"field {self.target_field!r} has neither `source_fields` nor "
                f"`generated` — every target column must say where it comes "
                f"from (this is exactly the skeleton-dimension bug, B6)")
        if self.source_fields and self.generated:
            raise ValueError(
                f"field {self.target_field!r} is both mapped and generated; "
                f"pick one")
        return self


class JoinEdge(BaseModel):
    """One join in a multi-source fact's fan-in.

    The old prose ``#### Join Graph`` recorded this as free text the parser
    couldn't read (A4b). As a model, ``left``/``right`` are real column
    references and ``kind`` distinguishes the consolidating join (source→source)
    from a dimension FK lookup, so ConfigGenerator gets populated conditions
    instead of empty ones.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal["consolidate", "lookup"] = "consolidate"
    left: str = Field(min_length=1, description="`<alias>.<column>`")
    right: str = Field(min_length=1, description="`<alias>.<column>`")
    how: Literal["inner", "left"] = "left"


class SourceRef(BaseModel):
    """A physical source this target reads from.

    Physical, not slug: ``system`` + ``table`` are the real names the profiler
    saw (finding A5 — the mapper used to cite catalogue slugs like
    ``bronze.merlin.product`` for a table physically named
    ``bronze_product_master.products``). ``alias`` is what the join edges use.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    alias: str = Field(min_length=1)
    system: str = Field(min_length=1)
    table: str = Field(min_length=1)


class Stage(BaseModel):
    """One deterministic transformation stage in the build plan."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: StageKind = Field(min_length=1)
    #: Stage-specific settings (e.g. ``natural_keys`` for check_duplicates).
    #: Validated by the capability manifest, not here.
    options: dict = Field(default_factory=dict)


class DQRule(BaseModel):
    """A data-quality rule to emit as a build-time check."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    field: str = Field(min_length=1)
    check: Literal["not_null", "unique", "domain", "range", "fk_orphan"]
    action: Literal["reject", "warn", "sentinel"] = "reject"
    #: Cross-links the finding this rule enforces, e.g. ``"DQ-002"``.
    finding: str | None = None
    params: dict = Field(default_factory=dict)


class CustomBlock(BaseModel):
    """A bespoke construct the schema does not model — declared, not smuggled.

    Maria's "rules for the ad-hoc stuff": when a table genuinely needs
    something the stable shape can't express, it goes here **with a reason**.
    The build suite treats an unrecognised custom block as needing human sign-off
    rather than silently ignoring it — the opposite of the prose free-for-all
    this schema replaces.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    reason: str = Field(min_length=1, description="Why the stable shape doesn't fit")
    payload: dict = Field(default_factory=dict)


class MappingSpec(BaseModel):
    """The full source-to-target contract for one built table.

    Emitted by the Mapper, consumed by the build suite. Everything the old
    markdown carried, as validated structure — and the ``.md`` is rendered from
    *this*, so the human deliverable and the machine contract can never drift.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    spec_version: Literal["1.0"] = "1.0"
    generated_by: str = "mapper-agent (#56413)"

    target_id: str = Field(min_length=1, description="e.g. 'gold.fact.f_sales_line'")
    target_kind: TargetKind
    layer: Layer
    grain: str = Field(min_length=1)
    scd: SCDType = "none"

    sources: list[SourceRef] = Field(default_factory=list)
    load_mode: Literal["full", "incremental"] = "full"
    watermark: str | None = None

    fields: list[FieldMapping] = Field(default_factory=list)
    joins: list[JoinEdge] = Field(default_factory=list)
    stages: list[Stage] = Field(default_factory=list)
    dq_rules: list[DQRule] = Field(default_factory=list)
    custom: list[CustomBlock] = Field(default_factory=list)

    # ---- convenience accessors (build reads these instead of re-parsing) ----

    def field(self, target: str) -> FieldMapping | None:
        return next((f for f in self.fields if f.target_field == target), None)

    @property
    def foreign_keys(self) -> list[FieldMapping]:
        return [f for f in self.fields if f.role == "foreign"]

    @property
    def natural_keys(self) -> list[str]:
        return [f.target_field for f in self.fields if f.role == "natural"]

    @model_validator(mode="after")
    def _spec_invariants(self) -> Self:
        # A spec with no field mappings is the A4 failure — a "design doc"
        # masquerading as a mapping. Fail here, at emit, not in the parser.
        if not self.fields:
            raise ValueError(
                f"{self.target_id}: mapping spec has no field mappings — a "
                f"design doc is not a buildable mapping (Kingsway A4)")

        # Every FK must reference a field's declared target, and incremental
        # load must name its watermark. Both are cheap to check here and
        # expensive to discover in Spark.
        if self.load_mode == "incremental" and not self.watermark:
            raise ValueError(
                f"{self.target_id}: load_mode 'incremental' needs a `watermark`")

        aliases = {s.alias for s in self.sources}
        for j in (*self.joins,):
            for side in (j.left, j.right):
                alias = side.split(".", 1)[0]
                if aliases and alias not in aliases:
                    raise ValueError(
                        f"{self.target_id}: join references alias {alias!r} "
                        f"which is not among declared sources {sorted(aliases)}")
        return self


class MappingSpecPackage(BaseModel):
    """Versioned machine hand-off containing all mappings for one engagement run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    package_version: Literal["1.0"] = "1.0"
    specs: list[MappingSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_targets(self) -> Self:
        targets = [spec.target_id for spec in self.specs]
        duplicates = sorted({target for target in targets if targets.count(target) > 1})
        if duplicates:
            raise ValueError(f"mapping package has duplicate targets: {duplicates}")
        return self

    def spec_for(self, target_id: str) -> MappingSpec | None:
        return next((spec for spec in self.specs if spec.target_id == target_id), None)
