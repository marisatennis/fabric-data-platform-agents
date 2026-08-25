"""Starvation gates — a stage that consumed or produced nothing must not pass.

Kingsway finding A3 (#58346). The trial fed modelling a defective catalogue:
the Modeller built an empty logical model, the Mapper wrote zero mapping files,
and every stage reported ``success=True``. Nothing raised, nothing warned, and
the run report was indistinguishable from a good one.

The invariant these tests protect: **green means it worked, not that there was
nothing to do.** Without it the eval harness can't tell a real pass from a
silent skip, which makes every other fix in the backlog unverifiable.
"""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.core.guards import (
    StageStarvedError,
    require_inputs,
    require_outputs,
)
from data_platform_agents.discovery.schemas.catalog import (
    CatalogFrontmatter,
    Dimension,
    EngagementMeta,
    Fact,
    Owner,
    RequirementsCatalog,
    SilverEntity,
    Source,
)
from data_platform_agents.modelling.agents.mapper import SourceToTargetMapper
from data_platform_agents.modelling.agents.modeller import Modeller
from data_platform_agents.planning.planner import plan_backlog


# --------------------------------------------------------------- the primitive

class TestGuardPrimitive:
    def test_passes_when_everything_has_content(self):
        require_inputs("Stage", sources=3, facts=1)      # must not raise
        require_outputs("Stage", entities=2)

    def test_raises_on_a_zero_count(self):
        with pytest.raises(StageStarvedError) as exc:
            require_inputs("Modeller", sources=0, facts=2)
        assert exc.value.stage == "Modeller"
        assert exc.value.direction == "input"
        assert exc.value.empty == {"sources": 0}

    def test_message_names_what_was_empty_and_what_was_not(self):
        """The message is the product — it has to point upstream."""
        with pytest.raises(StageStarvedError, match=r"sources is empty.*facts=2"):
            require_inputs("Modeller", sources=0, facts=2)

    def test_reports_every_empty_input_not_just_the_first(self):
        with pytest.raises(StageStarvedError) as exc:
            require_inputs("Modeller", sources=0, facts=0, dimensions=4)
        assert set(exc.value.empty) == {"sources", "facts"}
        assert exc.value.present == {"dimensions": 4}

    def test_output_direction_is_distinguished(self):
        """Fed-nothing and produced-nothing are different bugs."""
        with pytest.raises(StageStarvedError) as exc:
            require_outputs("Mapper", mapping_files=0)
        assert exc.value.direction == "output"

    def test_allow_empty_is_an_explicit_per_call_escape(self):
        require_inputs("Stage", allow_empty=True, sources=0)
        require_outputs("Stage", allow_empty=True, entities=0)

    def test_guard_is_not_env_toggleable(self, monkeypatch):
        """Unlike the budget/stall guards this is a correctness invariant, so
        no env var may switch it off."""
        for var in ("AGENT_ALLOW_EMPTY", "DP_ALLOW_EMPTY", "AGENT_MAX_TOKENS"):
            monkeypatch.setenv(var, "1")
        with pytest.raises(StageStarvedError):
            require_inputs("Stage", sources=0)


# ------------------------------------------------------------------- modelling

def _frontmatter() -> CatalogFrontmatter:
    return CatalogFrontmatter(
        template_version="0.2",
        template_type="requirements-catalog",
        engagement=EngagementMeta(client="Kingsway Retail", project="Trading Pack",
                                  start_date=date(2026, 6, 1)),
        phase="design_refinement",
    )


def _owner() -> Owner:
    return Owner(name="Sam Reid", role="Data Owner", email="sam.reid@example.com")


def _empty_catalog() -> RequirementsCatalog:
    """What discovery actually handed modelling on 2026-07-12: valid document,
    every structural section dropped (finding A1). This parses, validates, and
    used to sail through the whole modelling suite as a success."""
    return RequirementsCatalog(frontmatter=_frontmatter())


def _modellable_catalog() -> RequirementsCatalog:
    owner = _owner()
    return RequirementsCatalog(
        frontmatter=_frontmatter(),
        sources=[Source(id="S-001", name="Vista POS", business_owner=owner,
                        technical_owner=owner, data_owner=owner)],
        silver_entities=[SilverEntity(id="SE-001", name="pos_order_line",
                                      grain="one row per order line",
                                      business_key=["order_line_id"],
                                      data_owner=owner, sources=["S-001"])],
        dimensions=[Dimension(id="D-001", name="d_store",
                              grain="one row per store", scd="scd1",
                              data_owner=owner)],
        facts=[Fact(name="f_sales_line", grain="one row per order line",
                    source_silver_entities=["SE-001"],
                    conformed_dimensions=["d_store"], owner=owner)],
    )


class TestModellerGate:
    @pytest.mark.asyncio
    async def test_starved_catalogue_fails_instead_of_succeeding_empty(self, mock_runtime):
        """The exact Kingsway regression: this used to return COMPLETED.

        Post-M1 the gate runs after derivation and checks modellable_items only
        (not sources — profiling is a separate, optional input). An empty
        catalogue derives nothing, so modellable_items is 0 and it still fails."""
        agent = Modeller(mock_runtime)
        result = await agent.execute("model it", AgentContext(
            workflow_id="w1", artifacts={"catalog": _empty_catalog()}))
        assert result.status == AgentStatus.FAILED
        assert "starved" in result.error
        assert "modellable_items" in result.error

    @pytest.mark.asyncio
    async def test_allow_empty_metadata_restores_the_old_behaviour(self, mock_runtime):
        agent = Modeller(mock_runtime)
        result = await agent.execute("model it", AgentContext(
            workflow_id="w1", artifacts={"catalog": _empty_catalog()},
            metadata={"allow_empty": True}))
        assert result.status == AgentStatus.COMPLETED

    @pytest.mark.asyncio
    async def test_a_real_catalogue_still_models(self, mock_runtime):
        agent = Modeller(mock_runtime)
        result = await agent.execute("model it", AgentContext(
            workflow_id="w1", artifacts={"catalog": _modellable_catalog()}))
        assert result.status == AgentStatus.COMPLETED
        assert result.artifacts["logical_model"].entities

    @pytest.mark.asyncio
    async def test_missing_catalog_still_reports_the_type_error(self, mock_runtime):
        """The starvation gate must not swallow the pre-existing contract check."""
        agent = Modeller(mock_runtime)
        result = await agent.execute("model it", AgentContext(workflow_id="w1"))
        assert result.status == AgentStatus.FAILED
        assert "RequirementsCatalog" in result.error


class TestMapperGate:
    @pytest.mark.asyncio
    async def test_empty_logical_model_fails(self, mock_runtime):
        from data_platform_agents.modelling.schemas.logical_model import LogicalModel

        agent = SourceToTargetMapper(mock_runtime)
        result = await agent.execute("map it", AgentContext(
            workflow_id="w1",
            artifacts={"logical_model": LogicalModel(), "catalog": _modellable_catalog()}))
        assert result.status == AgentStatus.FAILED
        assert "model_entities" in result.error


# -------------------------------------------------------------------- planning

class TestPlannerGate:
    def test_factless_catalogue_raises(self):
        with pytest.raises(StageStarvedError, match="facts is empty"):
            plan_backlog(_empty_catalog())

    def test_allow_empty_opt_out(self):
        backlog = plan_backlog(_empty_catalog(), allow_empty=True)
        assert backlog.epics == []

    def test_real_catalogue_plans(self):
        backlog = plan_backlog(_modellable_catalog())
        assert backlog.epics


# ------------------------------------------------------------------- discovery

class TestDiscoveryEmptyStageWarning:
    """Discovery warns rather than fails: one email genuinely may yield
    nothing. But it must be visible in the run summary."""

    def _summary(self):
        from data_platform_agents.discovery.workflows.intake import IntakeRunSummary
        return IntakeRunSummary(engagement_id="kingsway", artifact_kind="email",
                                artifact_ref="x.eml")

    def test_zero_emitted_flags_the_stage_without_failing_the_run(self):
        s = self._summary()
        s._stage("extract", detail="0 cited items", emitted=0)
        assert s.stages[0].empty is True
        assert s.stages[0].status == "ok"
        assert s.ok is True
        assert s.starved_stages == ["extract"]

    def test_non_zero_emitted_is_not_flagged(self):
        s = self._summary()
        s._stage("extract", detail="42 cited items", emitted=42)
        assert s.stages[0].empty is False
        assert s.starved_stages == []

    def test_stages_that_do_not_report_a_count_are_never_flagged(self):
        """Zero contradictions is good news — only stages that pass `emitted`
        participate, so the warning stays meaningful."""
        s = self._summary()
        s._stage("contradiction-find", detail="0 contradictions")
        assert s.stages[0].empty is False

    def test_a_failed_stage_is_not_relabelled_as_merely_empty(self):
        s = self._summary()
        s._stage("extract", "failed", detail="boom", emitted=0)
        assert s.stages[0].empty is False
        assert s.stages[0].status == "failed"
        assert s.ok is False
