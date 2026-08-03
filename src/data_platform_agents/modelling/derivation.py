"""Derive the dimensional model from requirements (#58356) — the M1 reasoning.

This is the step the Modeller was missing. It used to read ``catalog.facts`` and
``catalog.dimensions`` — decisions someone else had already made — and transcribe
them. Under the discovery/modelling split, discovery emits **metrics and
stories**, and *deciding the model* is modelling's job:

    metrics measured at the same grain   → one fact
    the grain's "by X by Y" phrasing     → the dimensions that fact needs
    a dimension used by two or more facts → a conformed dimension

That first line is the "one model for multiple requirements" Maria asked for: a
dozen metrics about stock, stockouts and days-of-cover, all measured per store
per day, collapse into *one* periodic-snapshot fact — not a fact per metric and
not a star per report.

Deterministic by design, matching the rest of the modelling suite: grain and
dimensionality are read from the requirement text with explicit signals, and
every decision records its ``basis`` (explicit / inferred / default) in the
:class:`ModelRationale`. The genuinely ambiguous calls — a grain that can't be
read from prose — are marked ``inferred`` and are exactly what the LLM
judgement overlay (opt-in, degrades to this) is there to confirm. Nothing here
calls a model; it is unit-testable without Fabric or a backend.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..discovery.schemas.catalog import (
    Dimension,
    Fact,
    Metric,
    Owner,
    RequirementsCatalog,
    UserStory,
)
from .schemas.rationale import (
    DimensionRationale,
    FactRationale,
    ModelRationale,
    Provenance,
)


def _classify_dimension_type(dim_name: str, facts: list[Fact]) -> str:
    """Return the one dimension classification requirements can prove."""

    ref_count = sum(1 for fact in facts if dim_name in fact.conformed_dimensions)
    return "conformed" if ref_count >= 2 else "standalone"


# --------------------------------------------------------------------------- #
# Grain reading — the deterministic signals
# --------------------------------------------------------------------------- #

#: Periodicity cues that mark a snapshot grain. Order matters only for the
#: human grain phrasing; classify_fact_type does the typing.
_SNAPSHOT_CUES = (
    "per day",
    "daily",
    "each day",
    "per month",
    "monthly",
    "end of day",
    "end-of-day",
    "as of",
    "snapshot",
    "point in time",
    "on hand",
    "balance",
    "days of cover",
)

#: Period cues → periodicity of a snapshot grain, not a dimension of their own.
_PERIOD_CUES = {
    "day": "day",
    "daily": "day",
    "week": "week",
    "weekly": "week",
    "month": "month",
    "monthly": "month",
    "quarter": "quarter",
    "year": "year",
    "annual": "year",
}

#: The conformed dimensions the deterministic floor will recognise, by the
#: business nouns that imply them. Curated on purpose: minting a ``d_sales`` or
#: ``d_line`` from a noun fragment is worse than missing a slice — a wrong
#: dimension corrupts the star, a missing one is a review item the LLM overlay
#: (or a human) picks up. Recognition is whole-word presence anywhere in the
#: requirement text, which is more robust than a "by X" regex and can't invent.
_DIM_KEYWORDS: dict[str, str] = {
    "store": "d_store",
    "stores": "d_store",
    "branch": "d_store",
    "site": "d_store",
    "region": "d_store",
    "product": "d_product",
    "products": "d_product",
    "sku": "d_product",
    "skus": "d_product",
    "item": "d_product",
    "items": "d_product",
    "customer": "d_customer",
    "customers": "d_customer",
    "shopper": "d_customer",
    "channel": "d_channel",
    "channels": "d_channel",
    "supplier": "d_supplier",
    "suppliers": "d_supplier",
}

#: Dimension order when several are present, so f_x's dims read consistently
#: run to run regardless of word order in the prose.
_DIM_ORDER = ["d_date", "d_store", "d_product", "d_customer", "d_channel", "d_supplier"]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")


@dataclass
class _GrainReading:
    """What we could read from a metric + its stories about how it's measured."""

    is_snapshot: bool
    dimensions: list[str]  # conformed-dim names, canonical order
    period: str | None  # "day" / "month" / … when snapshot
    basis: str  # "explicit" | "inferred"
    phrasing: str  # the human grain sentence


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def _read_grain(metric: Metric, stories: list[UserStory]) -> _GrainReading:
    """Read grain signals from a metric's placement, definition and stories.

    Dimensions are recognised by whole-word presence of a curated business noun
    (``_DIM_KEYWORDS``) — never invented from a fragment. Periodicity and the
    snapshot/transaction split come from keyword cues. ``basis`` is ``explicit``
    when the metric carries a ``placement`` (someone stated where it sits) and
    ``inferred`` when only the prose spoke — the ``inferred`` calls are the
    review queue and what the LLM overlay confirms.
    """
    explicit = bool(metric.placement)
    corpus = " ".join(
        [
            metric.placement or "",
            metric.definition or "",
            metric.name or "",
            *[s.story for s in stories],
        ]
    ).lower()
    words = _words(corpus)

    is_snapshot = any(cue in corpus for cue in _SNAPSHOT_CUES)
    period = next((p for w, p in _PERIOD_CUES.items() if w in words), None)

    found = {d for w, d in _DIM_KEYWORDS.items() if w in words}
    if is_snapshot:
        found.add("d_date")
    dims = [d for d in _DIM_ORDER if d in found]

    slices = [d[2:] for d in dims if d != "d_date"]
    if is_snapshot:
        per = f"per {period}" if period else "per period"
        phrasing = f"one row {per}" + (" per " + " per ".join(slices) if slices else "")
        phrasing += " (periodic snapshot)"
    else:
        phrasing = "one row per transaction" + (f" per {' per '.join(slices)}" if slices else "")

    return _GrainReading(
        is_snapshot=is_snapshot,
        dimensions=dims,
        period=period,
        basis="explicit" if explicit else "inferred",
        phrasing=phrasing,
    )


def _grouping_key(metric: Metric, reading: _GrainReading) -> tuple:
    """The key metrics group on: same measurement ⇒ same fact.

    ``placement`` is the authoritative "these belong together" signal when the
    requirement carries it, so it dominates — every metric with the same
    placement lands in one fact regardless of prose wording. Absent placement,
    metrics group by their read grain signature (snapshot?, period, dims). This
    is where "many metrics, one fact" happens.
    """
    if metric.placement:
        return ("placement", _slug(metric.placement))
    return ("grain", reading.is_snapshot, reading.period, tuple(reading.dimensions))


# --------------------------------------------------------------------------- #
# Derivation
# --------------------------------------------------------------------------- #


@dataclass
class DerivedStructure:
    """The Modeller's decision: facts + dimensions + why. Facts/dimensions feed
    the existing ``build_logical_model``; rationale is carried to the docs."""

    facts: list[Fact] = field(default_factory=list)
    dimensions: list[Dimension] = field(default_factory=list)
    rationale: ModelRationale = field(default_factory=ModelRationale)


def _fact_name(is_snapshot: bool, metrics: list[Metric]) -> str:
    """A stable f_<subject> name for a grain group.

    Named for its subject (the shared token in the metrics' placements, else the
    first metric's leading noun), not for one metric — the fact serves them all.
    """
    if metrics and metrics[0].placement:
        base = _slug(metrics[0].placement).removeprefix("f_")
    else:
        base = _slug((metrics[0].name if metrics else "fact").split()[0])
    kind = "snapshot" if is_snapshot else "txn"
    base = base or "fact"
    return f"f_{base}_{kind}" if not base.endswith(kind) else f"f_{base}"


def _owner(metrics: list[Metric], catalog: RequirementsCatalog) -> Owner:
    for m in metrics:
        if m.metric_owner:
            return m.metric_owner
    return Owner(name="TBD", role="Data Owner")


def _all_metrics(catalog: RequirementsCatalog) -> list[Metric]:
    """The metrics the Modeller reasons over.

    Under the discovery/modelling split, metrics are a *requirement-level*
    section (``catalog.metrics``) — a metric is something the business asks to
    measure, decided before any fact exists. That top-level field is the target
    shape and is read first when present.

    Until the split lands, the current schema nests metrics inside
    ``Fact.metrics``. Reading those as the fallback lets M1 run and be tested on
    the catalogue as it exists today: it re-derives the grain grouping from the
    metrics regardless of how the input happened to bundle them, which is
    exactly the "many metrics, one fact" decision this module owns. Deduped by
    id so a metric bundled under several facts is reasoned about once.
    """
    top = list(getattr(catalog, "metrics", None) or [])
    if top:
        return [m for m in top if not m.superseded_by]
    seen: dict[str, Metric] = {}
    for f in catalog.facts:
        for m in f.metrics:
            if not m.superseded_by:
                seen.setdefault(m.id, m)
    return list(seen.values())


def derive_structural_model(catalog: RequirementsCatalog) -> DerivedStructure:
    """Derive facts and conformed dimensions from the catalogue's requirements.

    Uses metrics as the seed (a metric is a thing the business measures, and a
    measurement has a grain), the user stories that reference each metric for
    grain context, and groups by measurement grain into facts. Idempotent and
    pure — no model calls, no Fabric.
    """
    stories_by_metric: dict[str, list[UserStory]] = {}
    for s in catalog.user_stories:
        if s.superseded_by:
            continue
        for mid in s.linked_metrics:
            stories_by_metric.setdefault(mid, []).append(s)

    live_metrics = _all_metrics(catalog)

    # 1. Read each metric's grain, then group into candidate facts. Placement is
    #    the authoritative grouping signal; grain signature is the fallback.
    groups: dict[tuple, list[tuple[Metric, _GrainReading]]] = {}
    order: list[tuple] = []
    for m in live_metrics:
        reading = _read_grain(m, stories_by_metric.get(m.id, []))
        key = _grouping_key(m, reading)
        if key not in groups:
            order.append(key)
        groups.setdefault(key, []).append((m, reading))

    facts: list[Fact] = []
    fact_rationales: list[FactRationale] = []

    for key in order:
        members = groups[key]
        metrics = [m for m, _ in members]
        readings = [r for _, r in members]

        # Merge the group: a fact is a snapshot if any member reads as one, and
        # its dimensions are the union across members (canonical order). This is
        # the consolidation — the metrics that share a placement share a grain.
        is_snapshot = any(r.is_snapshot for r in readings)
        dims = [d for d in _DIM_ORDER if any(d in r.dimensions for r in readings)]
        if is_snapshot and "d_date" not in dims:
            dims.insert(0, "d_date")
        period = next((r.period for r in readings if r.period), None)
        grain_basis = "explicit" if all(r.basis == "explicit" for r in readings) else "inferred"

        slices = [d[2:] for d in dims if d != "d_date"]
        if is_snapshot:
            per = f"per {period}" if period else "per period"
            grain = (
                f"one row {per}"
                + (" per " + " per ".join(slices) if slices else "")
                + " (periodic snapshot)"
            )
            fact_type = "periodic_snapshot"
        else:
            grain = "one row per transaction" + (f" per {' per '.join(slices)}" if slices else "")
            fact_type = "transaction" if metrics else "factless"

        name = _fact_name(is_snapshot, metrics)
        if any(f.name == name for f in facts):
            name = f"{name}_{len(facts)}"

        stories = sorted({s.id for m in metrics for s in stories_by_metric.get(m.id, [])})
        use_cases = sorted({st.use_case for m in metrics for st in stories_by_metric.get(m.id, [])})
        citations = sum(len(m.source) for m in metrics)

        facts.append(
            Fact(
                name=name,
                grain=grain,
                conformed_dimensions=dims,
                owner=_owner(metrics, catalog),
                metrics=list(metrics),
            )
        )

        n = len(metrics)
        fact_rationales.append(
            FactRationale(
                fact_name=name,
                grain=grain,
                grain_basis=grain_basis,
                fact_type=fact_type,
                fact_type_basis="explicit" if is_snapshot or metrics else "inferred",
                rationale=(
                    f"{n} metric{'s' if n != 1 else ''} measured at "
                    f"'{grain}' consolidate into one {fact_type} fact"
                    + (f" sliced by {', '.join(slices)}" if slices else "")
                ),
                provenance=Provenance(
                    metrics=[m.id for m in metrics],
                    user_stories=stories,
                    use_cases=use_cases,
                    citations=citations,
                ),
                consolidates_metrics=[m.id for m in metrics],
            )
        )

    # 2. Derive conformed dimensions from the facts' referenced dims.
    all_dim_names: list[str] = []
    for f in facts:
        for d in f.conformed_dimensions:
            if d not in all_dim_names:
                all_dim_names.append(d)

    dimensions: list[Dimension] = []
    dim_rationales: list[DimensionRationale] = []
    known_dims = set(_DIM_KEYWORDS.values()) | {"d_date"}
    for i, dname in enumerate(all_dim_names, 1):
        dim_type = _classify_dimension_type(dname, facts)
        referencing = [f.name for f in facts if dname in f.conformed_dimensions]
        grain = "one row per calendar date" if dname == "d_date" else f"one row per {dname[2:]}"
        dimensions.append(
            Dimension(
                id=f"D-{i:03d}",
                name=dname,
                grain=grain,
                scd="scd2",
                data_owner=Owner(name="TBD", role="Data Owner"),
            )
        )
        dim_rationales.append(
            DimensionRationale(
                dimension_name=dname,
                dimension_type=dim_type,
                referenced_by_facts=referencing,
                basis="explicit" if dname in known_dims else "inferred",
                rationale=(
                    f"{dname} is referenced by {len(referencing)} fact"
                    f"{'s' if len(referencing) != 1 else ''}"
                    f"{' — conformed' if dim_type == 'conformed' else ''}"
                ),
                provenance=Provenance(),
            )
        )

    unmodelled = [
        m.id
        for m in live_metrics
        if not any(m.id in fr.consolidates_metrics for fr in fact_rationales)
    ]

    return DerivedStructure(
        facts=facts,
        dimensions=dimensions,
        rationale=ModelRationale(
            facts=fact_rationales, dimensions=dim_rationales, unmodelled_metrics=unmodelled
        ),
    )
