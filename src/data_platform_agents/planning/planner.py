"""Deterministic backlog decomposition (Planning stage).

Turns an approved requirements catalogue (plus, optionally, the logical model and
rendered mapping files) into a :class:`ProposedBacklog`:

    Epic  = a data product (one per fact — the analytical deliverable)
      Feature: Design   → logical-model + mapping-doc tasks per table
      Feature: Build    → one build task per table (fact + conformed dims)
      Feature: Test     → DQ-test tasks per table + a golden-eval task

Deterministic and unit-testable — an LLM can later enrich titles/descriptions and
group facts into higher-level products, but the structure is derived from the
catalogue so it can't drift.

Known simplification: dimensions conformed across several facts get a build task
under each fact's epic. Hoisting shared dimensions into their own epic is a
follow-up (see docs/WORKFLOW.md).
"""

from __future__ import annotations

from ..core.guards import require_inputs, require_outputs
from ..discovery.schemas import RequirementsCatalog
from ..modelling.mapping import MappingFile
from .schemas.backlog import ProposedBacklog, ProposedRelation, ProposedWorkItem


def _humanize(name: str) -> str:
    stem = name.removeprefix("f_").removeprefix("d_")
    words = [w for w in stem.replace("-", "_").split("_") if w]
    return " ".join(words).strip().capitalize() or name


def _engagement_name(catalog: RequirementsCatalog) -> str:
    e = catalog.frontmatter.engagement
    return f"{e.client} — {e.project}"


def _rel_mapping(table: str, mapping_by_entity: dict[str, MappingFile]) -> list[ProposedRelation]:
    mf = mapping_by_entity.get(table)
    return [ProposedRelation(kind="mapping_file", ref=mf.path)] if mf else []


def _table_relations(
    table: str, mapping_by_entity: dict[str, MappingFile]
) -> list[ProposedRelation]:
    return [
        ProposedRelation(kind="entity", ref=table),
        *_rel_mapping(table, mapping_by_entity),
    ]


def plan_backlog(
    catalog: RequirementsCatalog,
    mapping_files: list[MappingFile] | None = None,
    *,
    engagement: str | None = None,
    allow_empty: bool = False,
) -> ProposedBacklog:
    """Decompose the catalogue into a proposed ADO backlog (not yet created).

    Raises :class:`StageStarvedError` when the catalogue carries no facts to
    plan against (#58346). Epics are derived one-per-fact, so a factless
    catalogue yields a backlog of zero work items — which is a broken upstream
    handoff, not a valid plan. Pass ``allow_empty=True`` where an empty backlog
    is genuinely the expected answer.
    """
    require_inputs("Planner", allow_empty=allow_empty, facts=len(catalog.facts))
    engagement = engagement or _engagement_name(catalog)
    mapping_by_entity = {mf.entity_id: mf for mf in (mapping_files or [])}

    epics: list[ProposedWorkItem] = []
    for fact in catalog.facts:
        product = _humanize(fact.name)
        pref = fact.name
        tables = [fact.name, *fact.conformed_dimensions]

        # --- Design feature ---
        design_tasks = [
            ProposedWorkItem(
                type="Task",
                title=f"Logical model — {product}",
                ref=f"{pref}-design-model",
                relations=[ProposedRelation(kind="entity", ref=fact.name)],
            )
        ]
        design_tasks += [
            ProposedWorkItem(
                type="Task",
                title=f"Mapping doc — {t}",
                ref=f"{pref}-design-map-{t}",
                relations=_table_relations(t, mapping_by_entity),
            )
            for t in tables
        ]
        design = ProposedWorkItem(
            type="Feature", title="Design", ref=f"{pref}-design", children=design_tasks
        )

        # --- Build feature (one task per table = one dp-agents run) ---
        build_tasks = [
            ProposedWorkItem(
                type="Task",
                title=f"Build {t}",
                description=f"Build the {t} table (dp-agents process-ticket).",
                ref=f"{pref}-build-{t}",
                relations=_table_relations(t, mapping_by_entity),
            )
            for t in tables
        ]
        build = ProposedWorkItem(
            type="Feature", title="Build", ref=f"{pref}-build", children=build_tasks
        )

        # --- Test / evaluation feature ---
        test_tasks = [
            ProposedWorkItem(
                type="Task",
                title=f"DQ tests — {t}",
                ref=f"{pref}-test-{t}",
                relations=[ProposedRelation(kind="entity", ref=t)],
            )
            for t in tables
        ]
        test_tasks.append(
            ProposedWorkItem(
                type="Task",
                title=f"Golden eval — {product}",
                description="Diff the built output against the golden reference for this product.",
                ref=f"{pref}-test-eval",
            )
        )
        test = ProposedWorkItem(
            type="Feature", title="Test / evaluation", ref=f"{pref}-test", children=test_tasks
        )

        # --- Epic (the data product) ---
        epic_rels = [ProposedRelation(kind="entity", ref=fact.name)]
        epic_rels += [ProposedRelation(kind="requirement", ref=m.id) for m in fact.metrics]
        epics.append(
            ProposedWorkItem(
                type="Epic",
                title=product,
                description=f"Data product: {product} (grain: {fact.grain}).",
                relations=epic_rels,
                ref=f"{pref}-epic",
                children=[design, build, test],
            )
        )

    require_outputs("Planner", allow_empty=allow_empty, epics=len(epics))
    return ProposedBacklog(engagement=engagement, epics=epics)
