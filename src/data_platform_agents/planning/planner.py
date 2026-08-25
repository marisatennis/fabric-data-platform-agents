"""Deterministic backlog decomposition (Planning stage).

Turns an approved requirements catalogue (plus, optionally, the logical model and
rendered mapping files) into a :class:`ProposedBacklog`:

    Epic  = a data product (one per fact — the analytical deliverable)
          + one shared conformed-dimensions epic when dimensions span facts
      Feature: Design   → logical-model + mapping-doc tasks per table
      Feature: Build    → one build task per table (fact + conformed dims)
      Feature: Test     → DQ-test tasks per table + a golden-eval task

Deterministic and unit-testable — an LLM can later enrich titles/descriptions and
group facts into higher-level products, but the structure is derived from the
catalogue so it can't drift.

Dimensions referenced by several facts are planned once in a dedicated
conformed-dimensions epic.  Each fact epic retains entity relations to the
shared dimensions it depends on.
"""

from __future__ import annotations

import collections
import heapq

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


def _mapping_task(
    table: str,
    ref_prefix: str,
    mapping_by_entity: dict[str, MappingFile],
) -> ProposedWorkItem:
    return ProposedWorkItem(
        type="Task",
        title=f"Mapping doc — {table}",
        ref=f"{ref_prefix}-design-map-{table}",
        relations=_table_relations(table, mapping_by_entity),
    )


def _build_task(
    table: str,
    ref_prefix: str,
    mapping_by_entity: dict[str, MappingFile],
    *,
    predecessors: list[str] | None = None,
) -> ProposedWorkItem:
    return ProposedWorkItem(
        type="Task",
        title=f"Build {table}",
        description=f"Build the {table} table (dp-agents process-ticket).",
        ref=f"{ref_prefix}-build-{table}",
        relations=[
            *_table_relations(table, mapping_by_entity),
            *[
                ProposedRelation(kind="predecessor", ref=ref)
                for ref in (predecessors or [])
            ],
        ],
    )


class BuildDependencyError(ValueError):
    """The proposed backlog has invalid Build-task dependency metadata."""


class BuildDependencyCycleError(BuildDependencyError):
    """Build-task predecessor links contain a cycle."""


def order_build_tasks(backlog: ProposedBacklog) -> list[ProposedWorkItem]:
    """Return Build tasks in stable predecessor-first topological order.

    Ties retain the backlog's depth-first declaration order, making the output
    deterministic while still allowing independent tables to run in any batch.
    """
    build_tasks = [
        item
        for item in backlog.flatten()
        if item.type == "Task" and item.title.startswith("Build ")
    ]
    by_ref: dict[str, ProposedWorkItem] = {}
    positions: dict[str, int] = {}
    for position, task in enumerate(build_tasks):
        if task.ref is None:
            raise BuildDependencyError(
                f"Build task {task.title!r} has no ref for dependency ordering"
            )
        if task.ref in by_ref:
            raise BuildDependencyError(f"Duplicate Build task ref: {task.ref!r}")
        by_ref[task.ref] = task
        positions[task.ref] = position

    successors: dict[str, list[str]] = {ref: [] for ref in by_ref}
    indegree: dict[str, int] = {ref: 0 for ref in by_ref}
    for task_ref, task in by_ref.items():
        predecessors = {
            relation.ref
            for relation in task.relations
            if relation.kind == "predecessor"
        }
        unknown = predecessors - by_ref.keys()
        if unknown:
            refs = ", ".join(sorted(unknown))
            raise BuildDependencyError(
                f"Build task {task_ref!r} references unknown predecessor(s): {refs}"
            )
        indegree[task_ref] = len(predecessors)
        for predecessor in predecessors:
            successors[predecessor].append(task_ref)

    ready = [
        (positions[ref], ref)
        for ref, dependency_count in indegree.items()
        if dependency_count == 0
    ]
    heapq.heapify(ready)
    ordered: list[ProposedWorkItem] = []
    while ready:
        _, task_ref = heapq.heappop(ready)
        ordered.append(by_ref[task_ref])
        for successor in sorted(successors[task_ref], key=positions.__getitem__):
            indegree[successor] -= 1
            if indegree[successor] == 0:
                heapq.heappush(ready, (positions[successor], successor))

    if len(ordered) != len(build_tasks):
        cyclic_refs = sorted(ref for ref, degree in indegree.items() if degree > 0)
        raise BuildDependencyCycleError(
            "Cycle detected in Build task predecessors: " + ", ".join(cyclic_refs)
        )
    return ordered


def _dq_task(table: str, ref_prefix: str) -> ProposedWorkItem:
    return ProposedWorkItem(
        type="Task",
        title=f"DQ tests — {table}",
        ref=f"{ref_prefix}-test-{table}",
        relations=[ProposedRelation(kind="entity", ref=table)],
    )


def _shared_dimensions_epic(
    dimensions: list[str],
    mapping_by_entity: dict[str, MappingFile],
) -> ProposedWorkItem:
    """Plan each dimension shared across facts exactly once."""
    pref = "conformed-dimensions"
    design = ProposedWorkItem(
        type="Feature",
        title="Design",
        ref=f"{pref}-design",
        children=[_mapping_task(dim, pref, mapping_by_entity) for dim in dimensions],
    )
    build = ProposedWorkItem(
        type="Feature",
        title="Build",
        ref=f"{pref}-build",
        children=[_build_task(dim, pref, mapping_by_entity) for dim in dimensions],
    )
    test = ProposedWorkItem(
        type="Feature",
        title="Test / evaluation",
        ref=f"{pref}-test",
        children=[_dq_task(dim, pref) for dim in dimensions],
    )
    return ProposedWorkItem(
        type="Epic",
        title="Conformed dimensions",
        description="Shared dimensions used by more than one data product.",
        relations=[ProposedRelation(kind="entity", ref=dim) for dim in dimensions],
        ref=f"{pref}-epic",
        children=[design, build, test],
    )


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
    dimension_references = collections.Counter(
        dimension
        for fact in catalog.facts
        for dimension in set(fact.conformed_dimensions)
    )
    shared_dimensions = sorted(
        dimension for dimension, count in dimension_references.items() if count > 1
    )
    shared_dimension_set = set(shared_dimensions)

    epics: list[ProposedWorkItem] = []
    for fact in catalog.facts:
        product = _humanize(fact.name)
        pref = fact.name
        standalone_dimensions = list(
            dict.fromkeys(
                dimension
                for dimension in fact.conformed_dimensions
                if dimension not in shared_dimension_set
            )
        )
        tables = [fact.name, *standalone_dimensions]

        # --- Design feature ---
        design_tasks = [
            ProposedWorkItem(
                type="Task",
                title=f"Logical model — {product}",
                ref=f"{pref}-design-model",
                relations=[ProposedRelation(kind="entity", ref=fact.name)],
            )
        ]
        design_tasks += [_mapping_task(t, pref, mapping_by_entity) for t in tables]
        design = ProposedWorkItem(
            type="Feature", title="Design", ref=f"{pref}-design", children=design_tasks
        )

        # --- Build feature (one task per table = one dp-agents run) ---
        dimension_build_refs = [
            (
                f"conformed-dimensions-build-{dimension}"
                if dimension in shared_dimension_set
                else f"{pref}-build-{dimension}"
            )
            for dimension in dict.fromkeys(fact.conformed_dimensions)
        ]
        build_tasks = [
            _build_task(
                table,
                pref,
                mapping_by_entity,
                predecessors=dimension_build_refs if table == fact.name else None,
            )
            for table in tables
        ]
        build = ProposedWorkItem(
            type="Feature", title="Build", ref=f"{pref}-build", children=build_tasks
        )

        # --- Test / evaluation feature ---
        test_tasks = [_dq_task(t, pref) for t in tables]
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
        epic_rels = [
            ProposedRelation(kind="entity", ref=entity)
            for entity in [fact.name, *shared_dimensions]
            if entity == fact.name or entity in fact.conformed_dimensions
        ]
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

    if shared_dimensions:
        epics.append(_shared_dimensions_epic(shared_dimensions, mapping_by_entity))

    require_outputs("Planner", allow_empty=allow_empty, epics=len(epics))
    return ProposedBacklog(engagement=engagement, epics=epics)
