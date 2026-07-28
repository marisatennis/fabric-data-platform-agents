"""Tests for the deterministic backlog planner + gated ADO creation."""

from __future__ import annotations

import pytest

from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.planning.ado import create_backlog_in_ado
from data_platform_agents.planning.agents import BacklogPlanner
from data_platform_agents.planning.planner import (
    BuildDependencyCycleError,
    order_build_tasks,
    plan_backlog,
)
from data_platform_agents.planning.schemas.backlog import (
    ProposedBacklog,
    ProposedRelation,
    ProposedWorkItem,
)


@pytest.fixture
def backlog(catalog, mapping_files):
    return plan_backlog(catalog, mapping_files)


class TestDecomposition:
    def test_one_epic_per_fact_and_one_for_shared_dimensions(self, backlog):
        assert [e.title for e in backlog.epics] == [
            "Sales line",
            "Stock snapshot",
            "Conformed dimensions",
        ]
        assert backlog.engagement == "Kingsway Retail Group — Retail Data Platform"

    def test_each_epic_has_design_build_test(self, backlog):
        for epic in backlog.epics:
            assert [f.title for f in epic.children] == ["Design", "Build", "Test / evaluation"]

    def test_build_tasks_one_per_table(self, backlog):
        sales = backlog.epics[0]
        build = next(f for f in sales.children if f.title == "Build")
        titles = {t.title for t in build.children}
        # The standalone customer dimension remains with its only fact.
        assert titles == {
            "Build f_sales_line",
            "Build d_customer",
        }

    def test_shared_dimensions_have_one_build_and_dq_task_globally(self, backlog):
        """Shared dimensions must not create duplicate ADO work across fact epics."""
        items = backlog.flatten()
        for dimension in ("d_store", "d_product"):
            assert sum(item.title == f"Build {dimension}" for item in items) == 1
            assert sum(item.title == f"DQ tests — {dimension}" for item in items) == 1

        shared = next(epic for epic in backlog.epics if epic.title == "Conformed dimensions")
        build = next(feature for feature in shared.children if feature.title == "Build")
        assert {task.title for task in build.children} == {
            "Build d_store",
            "Build d_product",
        }

    def test_each_fact_references_the_shared_dimensions_it_uses(self, backlog):
        """Hoisting work must preserve dependencies for every consuming fact."""
        for epic in backlog.epics[:2]:
            entity_refs = {relation.ref for relation in epic.relations if relation.kind == "entity"}
            assert {"d_store", "d_product"} <= entity_refs

    def test_standalone_dimension_stays_under_its_fact_epic(self, backlog):
        """A single-fact dimension is not conformed and must not be over-merged."""
        sales = backlog.epics[0]
        sales_tasks = [task for feature in sales.children for task in feature.children]
        assert sum(task.title == "Build d_customer" for task in sales_tasks) == 1
        assert sum(task.title == "DQ tests — d_customer" for task in sales_tasks) == 1

        shared = next(epic for epic in backlog.epics if epic.title == "Conformed dimensions")
        assert all(
            relation.ref != "d_customer"
            for item in shared.walk()
            for relation in item.relations
        )

    def test_build_task_carries_mapping_and_entity_relations(self, backlog):
        sales = backlog.epics[0]
        build = next(f for f in sales.children if f.title == "Build")
        fact_task = next(t for t in build.children if t.title == "Build f_sales_line")
        kinds = {(r.kind, r.ref) for r in fact_task.relations}
        assert ("entity", "f_sales_line") in kinds
        assert ("mapping_file", "design/mapping/gold/f_sales_line.md") in kinds

    def test_epic_links_metrics(self, backlog):
        sales = backlog.epics[0]
        assert ("requirement", "M-001") in {(r.kind, r.ref) for r in sales.relations}

    def test_test_feature_has_golden_eval(self, backlog):
        sales = backlog.epics[0]
        test = next(f for f in sales.children if f.title == "Test / evaluation")
        assert any(t.title == "Golden eval — Sales line" for t in test.children)

    def test_counts(self, backlog):
        c = backlog.counts()
        assert c["Epic"] == 3
        assert c["Feature"] == 9  # 3 per fact/shared-dimension epic
        # Before deduplication: 25. Shared d_store/d_product now have one
        # mapping, Build, and DQ task each instead of one set per fact.
        assert c["Task"] == 19

    def test_conformed_build_count_equals_distinct_shared_dimensions(self, backlog):
        """Task volume must scale with unique shared dimensions, not references."""
        shared_dimension_names = {"d_store", "d_product"}
        build_tasks = [
            item
            for item in backlog.flatten()
            if item.title in {f"Build {name}" for name in shared_dimension_names}
        ]
        assert len(build_tasks) == len(shared_dimension_names)

    def test_fact_build_links_every_dimension_build_as_a_predecessor(self, backlog):
        """A batch runner needs explicit plan-time links, not late runtime failures."""
        fact = next(item for item in backlog.flatten() if item.title == "Build f_sales_line")
        predecessors = {
            relation.ref for relation in fact.relations if relation.kind == "predecessor"
        }
        assert predecessors == {
            "conformed-dimensions-build-d_store",
            "conformed-dimensions-build-d_product",
            "f_sales_line-build-d_customer",
        }

    def test_topological_order_puts_dimensions_before_dependent_facts(self, backlog):
        """Stable scheduling must build shared and standalone dimensions first."""
        ordered_refs = [task.ref for task in order_build_tasks(backlog)]
        fact_position = ordered_refs.index("f_sales_line-build-f_sales_line")
        for dimension_ref in (
            "conformed-dimensions-build-d_store",
            "conformed-dimensions-build-d_product",
            "f_sales_line-build-d_customer",
        ):
            assert ordered_refs.index(dimension_ref) < fact_position

        # Repeated calls preserve the same tie-breaking for independent tasks.
        assert ordered_refs == [task.ref for task in order_build_tasks(backlog)]

    def test_topological_order_rejects_cycles_with_typed_error(self):
        """Malformed plans must fail clearly instead of leaving a runner looping."""
        first = ProposedWorkItem(
            type="Task",
            title="Build d_first",
            ref="build-first",
            relations=[ProposedRelation(kind="predecessor", ref="build-second")],
        )
        second = ProposedWorkItem(
            type="Task",
            title="Build d_second",
            ref="build-second",
            relations=[ProposedRelation(kind="predecessor", ref="build-first")],
        )
        backlog = ProposedBacklog(
            engagement="Cycle test",
            epics=[
                ProposedWorkItem(
                    type="Epic",
                    title="Cyclic product",
                    children=[first, second],
                )
            ],
        )

        with pytest.raises(BuildDependencyCycleError, match="Cycle detected"):
            order_build_tasks(backlog)


class TestGatedCreation:
    def test_creates_full_hierarchy(self, backlog, fake_ado):
        refs = create_backlog_in_ado(backlog, fake_ado, area_path="Kingsway\\Retail")
        # every proposed item got created
        assert len(fake_ado.calls) == len(backlog.flatten())
        # epics created with no parent; features/tasks with a parent
        by_id = {c["id"]: c for c in fake_ado.calls}
        epics = [c for c in fake_ado.calls if c["type"] == "Epic"]
        assert all(c["parent_id"] is None for c in epics)
        feats = [c for c in fake_ado.calls if c["type"] == "Feature"]
        assert all(by_id[c["parent_id"]]["type"] == "Epic" for c in feats)
        tasks = [c for c in fake_ado.calls if c["type"] == "Task"]
        assert all(by_id[c["parent_id"]]["type"] == "Feature" for c in tasks)
        # ref → id map returned
        assert refs["f_sales_line-epic"] in by_id

    def test_relations_go_into_description(self, backlog, fake_ado):
        create_backlog_in_ado(backlog, fake_ado)
        build_fact = next(c for c in fake_ado.calls if c["title"] == "Build f_sales_line")
        assert "mapping_file: design/mapping/gold/f_sales_line.md" in build_fact["description"]


class TestAgent:
    @pytest.fixture
    def agent(self, mock_runtime):
        return BacklogPlanner(mock_runtime)

    @pytest.mark.asyncio
    async def test_execute_proposes_only(self, agent, catalog, mapping_files, fake_ado):
        ctx = AgentContext(
            workflow_id="wf",
            artifacts={"catalog": catalog, "mapping_files": mapping_files},
        )
        result = await agent.execute("Plan the backlog", ctx)
        assert result.status == AgentStatus.COMPLETED
        assert result.output["counts"]["Epic"] == 3
        assert "no ADO work items created" in result.output["note"]
        # execute must NOT have touched ADO
        assert fake_ado.calls == []
        assert result.artifacts["proposed_backlog"].engagement.startswith("Kingsway")

    @pytest.mark.asyncio
    async def test_execute_requires_catalog(self, agent):
        result = await agent.execute("Plan", AgentContext(workflow_id="wf", artifacts={}))
        assert result.status == AgentStatus.FAILED

    def test_create_approved_is_the_gate(self, agent, catalog, fake_ado):
        backlog = agent.plan(catalog)
        assert fake_ado.calls == []          # planning alone writes nothing
        refs = agent.create_approved(backlog, fake_ado)   # explicit approval step
        assert len(refs) == len(backlog.flatten())
        assert len(fake_ado.calls) > 0
