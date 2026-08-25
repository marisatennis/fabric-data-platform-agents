"""Deterministic transformation-design engine (#56413 — the modelling core).

Turns the approved catalog + the logical model + profiled source schemas into a
:class:`~.schemas.transform.TransformationDesign`: how each silver entity is
consolidated from its sources, how each gold fact/dimension is built, its Kimball
**type**, the **join graph** that fans multiple sources in, the **FK-resolution
joins** that populate dimension surrogates, and the stage-by-stage
**pseudocode**.

Everything derivable from a real rule is derived here (grain → fact type,
fact-reference count → conformed vs standalone, single-source → no join, SCD2 →
history stage). Genuinely ambiguous joins — which source column matches a
dimension's business key, how to consolidate multiple sources — are emitted with
``inferred=True`` so the judgement layer (:mod:`.judgement`) or a human confirms
them rather than the engine guessing silently.
"""

from __future__ import annotations

import re

from ..discovery.schemas import (
    Dimension,
    Fact,
    RequirementsCatalog,
    SilverEntity,
    Source,
)
from .profiling.profiler import SourceProfileReport, TableProfile
from .schemas import LogicalEntity, LogicalModel
from .schemas.transform import (
    DimensionType,
    FactType,
    FKResolution,
    GoldDesign,
    JoinEdge,
    LoadMode,
    SilverDesign,
    SourceRef,
    TransformationDesign,
    TransformStage,
)

_WATERMARK_HINTS = ("updated", "modified", "last_", "changed", "_ts", "timestamp", "loaded")


def _slug(text: str) -> str:
    """``"Meridian CRM"`` → ``"meridian_crm"``; safe as a schema/table stem."""
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", text.lower())).strip("_")


def _short_system(name: str) -> str:
    """First meaningful token of a source name — a short routing-key *proposal*.

    The real routing key is engagement config (``SILVER_ALLOWED_SOURCE_SYSTEMS``);
    the engine can only propose a stem from the source's name. ``"Vista POS — web
    checkout"`` → ``"vista"``.
    """
    slug = _slug(name)
    return slug.split("_")[0] if slug else "source"


# --------------------------------------------------------------------------- #
# Type classification
# --------------------------------------------------------------------------- #


def classify_fact_type(grain: str, *, has_metrics: bool) -> FactType:
    """Classify a fact from its grain phrasing (+ whether it carries measures).

    An explicit annotation in the grain (``"(periodic snapshot fact)"``) always
    wins; otherwise heuristics on the grain wording, falling back to
    ``transaction`` for a measured fact and ``factless`` for one with no metrics.
    """
    g = grain.lower()
    if "factless" in g:
        return "factless"
    if "accumulating" in g:
        return "accumulating_snapshot"
    # Transaction grain wins over a reporting cadence. "one row per order
    # line per day" is still an order-line transaction, not a periodic stock
    # snapshot; treating "per day" first makes additive sales semi-additive.
    if has_metrics and any(
        tok in g for tok in ("order line", "transaction", "receipt line", "event")
    ):
        return "transaction"
    if any(tok in g for tok in ("periodic snapshot", "snapshot", "as of", "per day",
                                "end of day", "end-of-day", "balance", "point in time")):
        return "periodic_snapshot"
    if not has_metrics:
        return "factless"
    return "transaction"


def classify_dimension_type(dim_name: str, facts: list[Fact]) -> DimensionType:
    """Conformed (shared by >= 2 facts) vs standalone.

    The richer roles — role-playing, junk, degenerate, bridge — need signal this
    catalog doesn't carry deterministically (role naming, cardinality of flag
    columns, M:N link tables); they are a judgement-layer follow-up, so the
    engine only decides the one distinction it can prove.
    """
    ref_count = sum(1 for f in facts if dim_name in f.conformed_dimensions)
    return "conformed" if ref_count >= 2 else "standalone"


# --------------------------------------------------------------------------- #
# Silver design
# --------------------------------------------------------------------------- #


def _bronze_table(
    source: Source | None,
    source_system: str,
    table_hint: str,
    profiles: dict[str, TableProfile],
) -> str:
    """Best-effort bronze table id for a source.

    Prefers a profiled table whose name resembles the source; otherwise falls
    back to ``table_hint`` (the silver entity name) rather than the long source
    description, so the id stays readable without a profile.
    """
    name = source.name if source else source_system
    for tname in profiles:
        if _slug(tname) in (_slug(name), _slug(table_hint)):
            return f"bronze.{source_system}.{tname}"
    return f"bronze.{source_system}.{_slug(table_hint)}"


def _watermark_column(profiles: dict[str, TableProfile], table_hint: str) -> str | None:
    for tname, tp in profiles.items():
        if _slug(tname) != _slug(table_hint):
            continue
        for col in tp.columns:
            if any(h in col.name.lower() for h in _WATERMARK_HINTS):
                return col.name
    return None


def design_silver(
    se: SilverEntity,
    source_by_id: dict[str, Source],
    profiles: dict[str, TableProfile],
) -> SilverDesign:
    """Design one conformed silver entity from its bronze sources."""
    multi = len(se.sources) > 1
    _primary_src = source_by_id.get(se.sources[0]) if se.sources else None
    source_system = "transform" if multi else (
        _primary_src.source_system if _primary_src and _primary_src.source_system
        else _short_system(_primary_src.name if _primary_src else se.name)
    )

    sources: list[SourceRef] = []
    for i, sid in enumerate(se.sources):
        src = source_by_id.get(sid)
        sys_for_src = (
            src.source_system if src and src.source_system
            else _short_system(src.name) if src else source_system
        )
        sources.append(
            SourceRef(
                alias=f"s{i}" if multi else "src",
                table=_bronze_table(
                    src, sys_for_src if multi else source_system, se.name, profiles
                ),
            )
        )
    if not sources:  # silver with no declared source — a placeholder input
        sources.append(SourceRef(alias="src", table=f"bronze.{source_system}.{_slug(se.name)}"))

    # Multi-source fan-in: join the extra sources onto the first on the shared
    # business key (inferred — the exact key needs schema/judgement confirmation).
    join_graph: list[JoinEdge] = []
    if multi:
        key = se.business_key[0] if se.business_key else "id"
        for ref in sources[1:]:
            join_graph.append(
                JoinEdge(left=f"{sources[0].alias}.{key}", right=f"{ref.alias}.{key}",
                         join_type="left", inferred=True)
            )

    stages = _silver_stages(se, sources, join_graph)
    wm = _watermark_column(profiles, se.name) or (
        _watermark_column(profiles, source_by_id[se.sources[0]].name)
        if se.sources and se.sources[0] in source_by_id else None
    )
    load_mode = LoadMode(mode="incremental", watermark_column=wm) if wm else LoadMode()

    return SilverDesign(
        silver_entity=se.id, name=se.name, source_system=source_system, grain=se.grain,
        sources=sources, join_graph=join_graph, stage_chain=stages, load_mode=load_mode,
    )


def _silver_stages(
    se: SilverEntity, sources: list[SourceRef], join_graph: list[JoinEdge]
) -> list[TransformStage]:
    bk = se.business_key or ["<natural key>"]
    stages = [
        TransformStage(
            name="base", kind="base",
            pseudocode=(
                f"Project + cast columns from {sources[0].table} "
                f"(alias {sources[0].alias})."
            ),
        )
    ]
    if join_graph:
        preds = "; ".join(e.render() for e in join_graph)
        joined = ", ".join(f"{r.table} ({r.alias})" for r in sources[1:])
        stages.append(TransformStage(
            name="join", kind="join",
            pseudocode=f"Fan in {joined} onto {sources[0].alias} — {preds}.",
        ))
        stages.append(TransformStage(
            name="conform", kind="conform",
            pseudocode="Standardise overlapping codes/units to the conformed values.",
        ))
    if se.dedup_rule or se.business_key:
        stages.append(TransformStage(
            name="dedupe", kind="dedupe", natural_keys=bk,
            pseudocode=(se.dedup_rule or f"dedupe_keep_last partitioned by {', '.join(bk)}."),
        ))
        stages.append(TransformStage(
            name="check_duplicates", kind="check_duplicates", natural_keys=bk,
            pseudocode=f"Reject rows with duplicate natural key ({', '.join(bk)}).",
        ))
    if se.scd == "scd2":
        stages.append(TransformStage(
            name="scd_history", kind="scd_history", natural_keys=bk,
            pseudocode=f"SCD2 merge on {', '.join(bk)}: close prior version, open new.",
        ))
    return stages


# --------------------------------------------------------------------------- #
# Gold design
# --------------------------------------------------------------------------- #


def _silver_ref(
    se: SilverEntity | None,
    se_id: str,
    alias: str,
    source_by_id: dict[str, Source] | None = None,
) -> SourceRef:
    if se is None:
        # A dimension with no source silver entity — typically a generated
        # conformed dim (calendar/date) or one still to be sourced.
        return SourceRef(alias=alias, table=f"silver.<system>.{se_id}", silver_entity=None)
    source = (source_by_id or {}).get(se.sources[0]) if se.sources else None
    system = "transform" if len(se.sources) > 1 else (
        source.source_system if source and source.source_system
        else _short_system(source.name) if source else _short_system(se.name)
    )
    return SourceRef(alias=alias, table=f"silver.{system}.{se.name}", silver_entity=se.id)


def design_gold_dimension(
    dim: Dimension,
    dim_type: DimensionType,
    se_by_id: dict[str, SilverEntity],
    source_by_id: dict[str, Source] | None = None,
) -> GoldDesign:
    se = se_by_id.get(dim.source_silver_entity or "") or next(
        (item for item in se_by_id.values()
         if _slug(item.name) == _slug(dim.name.removeprefix("d_"))),
        None,
    )
    src = _silver_ref(se, dim.source_silver_entity or dim.name, "d", source_by_id)
    stages = [
        TransformStage(name="base", kind="base",
                       pseudocode=f"Project the conformed attributes from {src.table}; "
                                  f"generate the surrogate key."),
    ]
    if dim.scd == "scd2":
        bk = se.business_key if se else []
        stages.append(TransformStage(
            name="scd_history", kind="scd_history", natural_keys=bk,
            pseudocode=f"SCD2 merge on {', '.join(bk) or '<natural key>'}: "
                       "version attribute changes over Valid_From/Valid_To.",
        ))
    return GoldDesign(
        entity_id=dim.name, kind="dimension", dimension_type=dim_type,
        sources=[src], stage_chain=stages,
    )


def design_gold_fact(
    fact: Fact,
    fact_entity: LogicalEntity,
    fact_type: FactType,
    catalog: RequirementsCatalog,
    se_by_id: dict[str, SilverEntity],
    dim_by_name: dict[str, Dimension],
    profiles: dict[str, TableProfile] | None = None,
    source_by_id: dict[str, Source] | None = None,
) -> GoldDesign:
    # ALL source silver entities (the current builder drops all but the first).
    sources: list[SourceRef] = [
        _silver_ref(se_by_id.get(se_id), se_id, f"f{i}", source_by_id)
        for i, se_id in enumerate(fact.source_silver_entities)
    ] or [SourceRef(alias="f0", table=f"silver.<system>.{fact.name}")]

    # Consolidate multiple source silvers onto the grain-defining first one.
    join_graph: list[JoinEdge] = []
    if len(sources) > 1:
        primary = se_by_id.get(fact.source_silver_entities[0])
        for index, ref in enumerate(sources[1:], start=1):
            secondary = se_by_id.get(fact.source_silver_entities[index])
            parent_key = _shared_profiled_key(primary, secondary, profiles or {})
            inferred = parent_key is None
            parent_key = parent_key or (
                primary.business_key[0] if primary and primary.business_key else "id"
            )
            join_graph.append(JoinEdge(
                left=f"{sources[0].alias}.{parent_key}", right=f"{ref.alias}.{parent_key}",
                join_type="left", inferred=inferred,
            ))

    # FK resolution: one dimension-surrogate lookup per conformed dimension.
    fk_resolutions: list[FKResolution] = []
    for col in fact_entity.keys("foreign"):
        dim_name = (col.references or "").split(".")[0]
        dim = dim_by_name.get(dim_name)
        dim_se = se_by_id.get(dim.source_silver_entity or "") if dim else None
        # Prefer the dimension's real business key; for a keyless dim (e.g. a
        # generated calendar/junk dim) fall back to the dim-name stem — a much
        # better guess than a generic placeholder (d_channel → "channel").
        nat_key = (
            dim_se.business_key[0] if dim_se and dim_se.business_key
            else (dim_name.removeprefix("d_") if dim_name else "natural_key")
        )
        surrogate = (col.references or f"{dim_name}.surrogate").split(".")[-1]
        fk_resolutions.append(FKResolution(
            fk_column=col.name, dimension=dim_name or "<dim>",
            fact_key=nat_key, dim_natural_key=nat_key, surrogate=surrogate,
            join_type="left", inferred=True,
        ))

    stages = _fact_stages(fact, sources, join_graph, fk_resolutions, fact_type)
    watermark = fact_entity.keys("watermark")
    load_mode = (
        LoadMode(mode="incremental", watermark_column=watermark[0].name)
        if watermark else LoadMode()
    )
    return GoldDesign(
        entity_id=fact.name, kind="fact", fact_type=fact_type,
        sources=sources, join_graph=join_graph, fk_resolutions=fk_resolutions,
        stage_chain=stages, load_mode=load_mode,
    )


def _shared_profiled_key(
    left: SilverEntity | None,
    right: SilverEntity | None,
    profiles: dict[str, TableProfile],
) -> str | None:
    """Choose a schema-proven shared join key, preferring documented keys."""
    if left is None or right is None:
        return None
    left_profile = next(
        (p for name, p in profiles.items() if _slug(name) == _slug(left.name)), None
    )
    right_profile = next(
        (p for name, p in profiles.items() if _slug(name) == _slug(right.name)), None
    )
    if left_profile is None or right_profile is None:
        return None
    left_names = {column.name.lower(): column.name for column in left_profile.columns}
    right_names = {column.name.lower(): column.name for column in right_profile.columns}
    shared = set(left_names) & set(right_names)
    documented = [*right.business_key, *left.business_key]
    for key in documented:
        if key.lower() in shared:
            return left_names[key.lower()]
    return None


def _fact_stages(
    fact: Fact,
    sources: list[SourceRef],
    join_graph: list[JoinEdge],
    fks: list[FKResolution],
    fact_type: FactType,
) -> list[TransformStage]:
    stages = [TransformStage(
        name="base", kind="base",
        pseudocode=f"Project + cast measures and business keys from {sources[0].table}.",
    )]
    if join_graph:
        preds = "; ".join(e.render() for e in join_graph)
        joined = ", ".join(f"{r.table} ({r.alias})" for r in sources[1:])
        stages.append(TransformStage(
            name="join_sources", kind="join",
            pseudocode=f"Consolidate {joined} onto {sources[0].alias} — {preds}.",
        ))
    for fk in fks:
        stages.append(TransformStage(
            name=f"lookup_{fk.dimension}", kind="lookup",
            pseudocode=f"Resolve {fk.fk_column}: {fk.render()}. "
                       "Fall back to the UNKNOWN member on no match.",
        ))
    if fact_type == "periodic_snapshot":
        stages.append(TransformStage(
            name="aggregate", kind="aggregate",
            pseudocode=f"Aggregate measures to the snapshot grain: {fact.grain}.",
        ))
    return stages


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def _profiled_columns(profiles: list[SourceProfileReport]) -> set[str]:
    """Every profiled column name, lowercased, pooled across all sources."""
    return {
        col.name.lower()
        for report in profiles
        for table in report.tables
        for col in table.columns
    }


def _key_column(alias_col: str) -> str:
    """``"f0.order_id"`` → ``"order_id"``; ``"order_id"`` → ``"order_id"``."""
    return alias_col.split(".")[-1].lower()


def verify_design_against_schema(
    design: TransformationDesign,
    profiles: SourceProfileReport | list[SourceProfileReport] | None,
) -> tuple[TransformationDesign, dict[str, list[str]]]:
    """Confirm ``inferred`` join/FK keys against the real profiled columns.

    Deterministic verification — no LLM. For every consolidation join and
    FK-resolution lookup the engine flagged ``inferred``, check whether the key
    column actually exists in the profiled sources. If it does, the guess is
    *confirmed* (``inferred`` cleared); if it doesn't, it stays flagged and
    becomes a judgement/human candidate. Returns the updated design and a report
    of ``{"verified": [...], "unresolved": [...]}``.

    This is the strongest form of verification available without a live run: the
    key is checked against columns that provably exist, not another guess.
    """
    if profiles is None:
        return design, {"verified": [], "unresolved": []}
    profile_list = [profiles] if isinstance(profiles, SourceProfileReport) else list(profiles)
    cols = _profiled_columns(profile_list)
    if not cols:
        return design, {"verified": [], "unresolved": []}

    verified: list[str] = []
    unresolved: list[str] = []

    def _check_edge(edge: JoinEdge, ctx: str) -> JoinEdge:
        if not edge.inferred:
            return edge
        key = _key_column(edge.right)
        if key in cols:
            verified.append(f"{ctx}: join key `{key}` confirmed in profiled schema")
            return edge.model_copy(update={"inferred": False})
        unresolved.append(f"{ctx}: join key `{key}` not found — needs confirmation")
        return edge

    def _check_fk(fk: FKResolution, ctx: str) -> FKResolution:
        if not fk.inferred:
            return fk
        if fk.fact_key.lower() in cols:
            verified.append(f"{ctx}: {fk.fk_column} key `{fk.fact_key}` confirmed")
            return fk.model_copy(update={"inferred": False})
        unresolved.append(
            f"{ctx}: {fk.fk_column} key `{fk.fact_key}` not found — needs confirmation"
        )
        return fk

    new_silver = [
        s.model_copy(update={
            "join_graph": [_check_edge(e, f"silver {s.name}") for e in s.join_graph]
        })
        for s in design.silver
    ]
    checked_natural_keys: set[tuple[str, str]] = set()
    for silver in new_silver:
        entity_keys = {
            key for stage in silver.stage_chain for key in stage.natural_keys
        }
        if not entity_keys:
            unresolved.append(
                f"silver {silver.name}: natural key is missing — needs confirmation"
            )
        for stage in silver.stage_chain:
            for key in stage.natural_keys:
                marker = (silver.name, key)
                if marker in checked_natural_keys:
                    continue
                checked_natural_keys.add(marker)
                if key == "<natural key>" or key.lower() not in cols:
                    unresolved.append(
                        f"silver {silver.name}: natural key `{key}` not found "
                        "in profiled schema — needs confirmation"
                    )
                else:
                    verified.append(
                        f"silver {silver.name}: natural key `{key}` confirmed"
                    )
    new_gold = [
        g.model_copy(update={
            "join_graph": [_check_edge(e, f"gold {g.entity_id}") for e in g.join_graph],
            "fk_resolutions": [_check_fk(fk, f"gold {g.entity_id}") for fk in g.fk_resolutions],
        })
        for g in design.gold
    ]
    updated = design.model_copy(update={"silver": new_silver, "gold": new_gold})
    return updated, {"verified": verified, "unresolved": unresolved}


def build_transformation_design(
    catalog: RequirementsCatalog,
    model: LogicalModel,
    profiles: SourceProfileReport | list[SourceProfileReport] | None = None,
) -> TransformationDesign:
    """Build the full silver + gold transformation design for an engagement."""
    if profiles is None:
        profile_list: list[SourceProfileReport] = []
    elif isinstance(profiles, SourceProfileReport):
        profile_list = [profiles]
    else:
        profile_list = list(profiles)
    table_profiles: dict[str, TableProfile] = {
        t.table: t for r in profile_list for t in r.tables
    }

    source_by_id = {s.id: s for s in catalog.sources}
    se_by_id = {se.id: se for se in catalog.silver_entities}
    dim_by_name = {d.name: d for d in catalog.dimensions}

    silver = [
        design_silver(se, source_by_id, table_profiles)
        for se in catalog.silver_entities
    ]

    gold: list[GoldDesign] = []
    for dim in catalog.dimensions:
        gold.append(design_gold_dimension(
            dim, classify_dimension_type(dim.name, catalog.facts), se_by_id, source_by_id
        ))
    for fact in catalog.facts:
        entity = model.entity(fact.name)
        if entity is None:
            continue
        gold.append(design_gold_fact(
            fact, entity,
            classify_fact_type(fact.grain, has_metrics=bool(fact.metrics)),
            catalog, se_by_id, dim_by_name, table_profiles, source_by_id,
        ))

    return TransformationDesign(
        silver=silver, gold=gold,
        note=("Silver consolidation + gold FK-resolution design derived from the "
              "approved catalog and profiled schemas. Joins marked *inferred* need "
              "schema/judgement confirmation."),
    )
