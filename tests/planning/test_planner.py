"""Tests for the deterministic backlog planner + gated ADO creation."""

from __future__ import annotations

import pytest

from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.planning.ado import create_backlog_in_ado
from data_platform_agents.planning.agents import BacklogPlanner
from data_platform_agents.planning.planner import plan_backlog


@pytest.fixture
def backlog(catalog, mapping_files):
    return plan_backlog(catalog, mapping_files)


class TestDecomposition:
    def test_one_epic_per_fact(self, backlog):
        assert [e.title for e in backlog.epics] == ["Sales line", "Stock snapshot"]
        assert backlog.engagement == "Kingsway Retail Group — Retail Data Platform"

    def test_each_epic_has_design_build_test(self, backlog):
        for epic in backlog.epics:
            assert [f.title for f in epic.children] == ["Design", "Build", "Test / evaluation"]

    def test_build_tasks_one_per_table(self, backlog):
        sales = backlog.epics[0]
        build = next(f for f in sales.children if f.title == "Build")
        titles = {t.title for t in build.children}
        # fact + its 3 conformed dims
        assert titles == {
            "Build f_sales_line", "Build d_store", "Build d_product", "Build d_customer"
        }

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
        assert c["Epic"] == 2
        assert c["Feature"] == 6  # 3 per epic
        # sales: design(1+4)+build(4)+test(4+1)=14 ; stock: design(1+3)+build(3)+test(3+1)=11
        assert c["Task"] == 25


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
        assert result.output["counts"]["Epic"] == 2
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
