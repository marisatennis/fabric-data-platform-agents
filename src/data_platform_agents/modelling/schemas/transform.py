"""Transformation-design schema (#56413 — the modelling core).

The :class:`~..schemas.LogicalModel` captures the star-schema *shape* (entities,
typed/keyed columns, FK relationships). This module captures **how you get from
source to target** — the part an engagement actually spends its time on:

- **Silver design** — for each conformed silver entity: which sources fan in, the
  **join graph** that consolidates them, and the **stage chain** (base → cleanse →
  dedupe → conform) that produces the cleansed entity.
- **Gold design** — for each fact/dimension: its **type** (Kimball taxonomy), the
  silver sources it draws on, the **FK-resolution joins** that populate each
  dimension surrogate, and its stage chain.
- **Transformation pseudocode** — a human-readable step per stage.

This is the artifact the mapper renders into the ``Join Graph`` + ``Stage Chain``
sections the build ``MappingParser`` already consumes (see
``docs/mapping_templates/silver.md``). The semantic model (measures /
relationships / filters) is a separate, later concern.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

#: Kimball fact-table taxonomy — drives the load pattern and grain semantics.
FactType = Literal[
    "transaction",            # one row per event/line; fully-additive measures
    "periodic_snapshot",      # one row per entity per period; semi-additive
    "accumulating_snapshot",  # one row per process instance; milestone dates
    "factless",               # no measures — event/coverage tracking
]

#: Dimension roles beyond SCD. ``conformed`` vs ``standalone`` is decided by how
#: many facts share the dimension; the richer roles need extra signal (see
#: :func:`..design.classify_dimension_type`).
DimensionType = Literal[
    "conformed",     # shared across >= 2 facts
    "standalone",    # used by a single fact
    "role_playing",  # same dimension referenced under multiple roles
    "junk",          # low-cardinality flags collapsed into one dimension
    "degenerate",    # dimension attribute carried on the fact, no table
    "bridge",        # many-to-many resolver
]

JoinType = Literal["inner", "left", "right", "full"]

#: Ordered stage kinds the generator understands (mirrors the silver template's
#: stage chain + the extra gold stages FK resolution needs).
StageKind = Literal[
    "base",              # project + cast from the source
    "dedupe",            # keep-last on the natural key
    "check_duplicates",  # fail/reject duplicate natural keys
    "join",              # fan-in: consolidate multiple sources
    "lookup",            # resolve a dimension surrogate (populate an FK)
    "scd_history",       # SCD2 merge on the natural key
    "aggregate",         # roll up to the declared grain
    "filter",            # row filter
    "conform",           # standardise codes/units to conformed values
]


class SourceRef(BaseModel):
    """One physical input to a transformation."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    alias: str = Field(min_length=1)
    table: str = Field(min_length=1)  # e.g. "bronze.crm.customers" / "silver.crm.customer"
    silver_entity: str | None = None  # SE-NNN this realises, when known


class JoinEdge(BaseModel):
    """One equality join predicate between two aliases."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    left: str = Field(min_length=1)   # "alias.column"
    right: str = Field(min_length=1)  # "alias.column"
    join_type: JoinType = "left"
    #: Set when the join key could not be resolved deterministically and is a
    #: best-effort guess the judgement layer (or a human) should confirm.
    inferred: bool = False

    def render(self) -> str:
        flag = "  *(inferred — confirm)*" if self.inferred else ""
        return f"`{self.left}` = `{self.right}` (`{self.join_type}`){flag}"


class TransformStage(BaseModel):
    """One step in a table's transformation, with its pseudocode."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    kind: StageKind
    pseudocode: str = Field(min_length=1)
    natural_keys: list[str] = Field(default_factory=list)


class LoadMode(BaseModel):
    """Full vs incremental load, with the source watermark for incremental."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    mode: Literal["full", "incremental"] = "full"
    watermark_column: str | None = None

    def render(self) -> str:
        if self.mode == "incremental" and self.watermark_column:
            return f"- Incremental --> [{self.watermark_column}]"
        return "- Full"


class SilverDesign(BaseModel):
    """How one conformed silver entity is built from its bronze sources."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    silver_entity: str = Field(min_length=1)  # SE-NNN
    name: str = Field(min_length=1)
    source_system: str = Field(min_length=1)  # routing key
    grain: str = Field(min_length=1)
    sources: list[SourceRef] = Field(default_factory=list)
    join_graph: list[JoinEdge] = Field(default_factory=list)
    stage_chain: list[TransformStage] = Field(default_factory=list)
    load_mode: LoadMode = Field(default_factory=LoadMode)

    @property
    def is_multi_source(self) -> bool:
        return len(self.sources) > 1


class FKResolution(BaseModel):
    """How one fact FK column is populated: a dimension-surrogate lookup join."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    fk_column: str = Field(min_length=1)        # FK_StoreID
    dimension: str = Field(min_length=1)        # d_store
    fact_key: str = Field(min_length=1)         # the fact-source business key
    dim_natural_key: str = Field(min_length=1)  # the dimension's natural key
    surrogate: str = Field(min_length=1)        # the surrogate to resolve
    join_type: JoinType = "left"
    inferred: bool = False

    def render(self) -> str:
        flag = "  *(inferred — confirm)*" if self.inferred else ""
        return (
            f"`fact.{self.fact_key}` = `{self.dimension}.{self.dim_natural_key}` "
            f"→ resolve `{self.surrogate}` (`{self.join_type}`){flag}"
        )


class GoldDesign(BaseModel):
    """How one gold fact/dimension is built from silver, with its type + joins."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    entity_id: str = Field(min_length=1)  # d_* / f_*
    kind: Literal["dimension", "fact"]
    fact_type: FactType | None = None
    dimension_type: DimensionType | None = None
    sources: list[SourceRef] = Field(default_factory=list)   # silver fan-in
    join_graph: list[JoinEdge] = Field(default_factory=list)  # multi-silver consolidation
    fk_resolutions: list[FKResolution] = Field(default_factory=list)
    stage_chain: list[TransformStage] = Field(default_factory=list)
    load_mode: LoadMode = Field(default_factory=LoadMode)

    @property
    def is_multi_source(self) -> bool:
        return len(self.sources) > 1


class TransformationDesign(BaseModel):
    """The full silver + gold transformation design for an engagement."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    generated_by: str = "modelling transformation design (#56413)"
    note: str | None = None
    silver: list[SilverDesign] = Field(default_factory=list)
    gold: list[GoldDesign] = Field(default_factory=list)

    def gold_for(self, entity_id: str) -> GoldDesign | None:
        return next((g for g in self.gold if g.entity_id == entity_id), None)

    def silver_for(self, silver_entity: str) -> SilverDesign | None:
        return next((s for s in self.silver if s.silver_entity == silver_entity), None)
