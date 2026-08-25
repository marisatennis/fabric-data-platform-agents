"""Tests for the conceptual/logical Modeller (#56412).

Builds the logical model from the approved Meridian catalog reconciled against
the three profiled source systems (crm / custodian / reference).
"""

from __future__ import annotations

import pytest

from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.modelling.agents.modeller import Modeller
from data_platform_agents.modelling.logical import build_logical_model
from data_platform_agents.modelling.schemas import LogicalModel


@pytest.fixture
def model(catalog, meridian_profiles) -> LogicalModel:
    return build_logical_model(catalog, meridian_profiles)


class TestStructure:
    def test_all_entities_present(self, model):
        assert {e.id for e in model.entities} == {
            "d_adviser", "d_product", "d_region", "f_aum_snapshot"
        }
        assert len(model.dimensions) == 3
        assert len(model.facts) == 1

    def test_relationships_fact_to_dims(self, model):
        assert len(model.relationships) == 3
        assert all(r.from_entity == "f_aum_snapshot" for r in model.relationships)
        assert all(r.cardinality == "many-to-one" for r in model.relationships)
        targets = {r.to_entity for r in model.relationships}
        assert targets == {"d_adviser", "d_product", "d_region"}

    def test_fact_without_metrics_is_not_promoted_to_logical_model(
        self, catalog, meridian_profiles,
    ):
        empty = catalog.facts[0].model_copy(
            update={"name": "f_unmeasured_event", "metrics": []})
        silver = catalog.silver_entities[0].model_copy(
            update={"id": "SE-999", "name": "unmeasured_event"})
        candidate = catalog.model_copy(update={
            "facts": [*catalog.facts, empty],
            "silver_entities": [*catalog.silver_entities, silver],
        })
        model = build_logical_model(candidate, meridian_profiles)
        assert model.entity("f_unmeasured_event") is None


class TestDimension:
    def test_surrogate_and_natural_keys(self, model):
        adviser = model.entity("d_adviser")
        assert adviser.keys("surrogate")[0].name == "AdviserID"
        assert adviser.keys("natural")[0].name == "AdviserNaturalID"
        assert adviser.keys("surrogate")[0].nullable is False

    def test_scd2_bookkeeping(self, model):
        adviser = model.entity("d_adviser")
        scd_cols = {c.name for c in adviser.keys("scd2")}
        assert scd_cols == {"Valid_From", "Valid_To", "Is_Current"}
        assert adviser.scd == "scd2"

    def test_descriptive_columns_from_profile(self, model):
        # Pulled from the real profiled crm.adviser table, minus the business key.
        adviser = model.entity("d_adviser")
        names = {c.name for c in adviser.columns}
        assert "AdviserName" in names
        assert "RegionCode" in names
        # The natural/business key (adviser_ref) isn't duplicated as an attribute.
        assert "AdviserRef" not in names

    def test_non_scd2_dimension_has_no_scd_columns(self, model):
        assert model.entity("d_product").keys("scd2") == []


class TestFact:
    def test_foreign_keys_and_references(self, model):
        fact = model.entity("f_aum_snapshot")
        fks = {c.name: c for c in fact.keys("foreign")}
        assert set(fks) == {"FK_AdviserID", "FK_ProductID", "FK_RegionID"}
        assert fks["FK_AdviserID"].references == "d_adviser.AdviserID"
        assert fks["FK_ProductID"].references == "d_product.ProductID"

    def test_measure_from_metric(self, model):
        fact = model.entity("f_aum_snapshot")
        measures = [c for c in fact.columns if c.measure]
        assert len(measures) == 1
        assert measures[0].description == "Assets under management at month end"

    def test_watermark(self, model):
        fact = model.entity("f_aum_snapshot")
        assert fact.keys("watermark")[0].name == "LastModifiedDate"

    def test_natural_key(self, model):
        fact = model.entity("f_aum_snapshot")
        assert fact.keys("natural")[0].name == "AumSnapshotNaturalID"


class TestModellerAgent:
    @pytest.fixture
    def agent(self, mock_runtime):
        return Modeller(mock_runtime)

    @pytest.mark.asyncio
    async def test_execute_builds_model(self, agent, catalog, meridian_profiles):
        ctx = AgentContext(
            workflow_id="wf",
            artifacts={"catalog": catalog, "profiles": meridian_profiles},
        )
        result = await agent.execute("Build the logical model", ctx)

        assert result.status == AgentStatus.COMPLETED
        assert set(result.output["dimensions"]) == {"d_adviser", "d_product", "d_region"}
        assert result.output["facts"] == ["f_aum_snapshot"]
        assert result.output["relationships"] == 3

        model = result.artifacts["logical_model"]
        assert isinstance(model, LogicalModel)
        assert len(model.entities) == 4

    @pytest.mark.asyncio
    async def test_execute_without_profiles_still_builds_skeleton(self, agent, catalog):
        ctx = AgentContext(workflow_id="wf", artifacts={"catalog": catalog})
        result = await agent.execute("Build", ctx)
        assert result.status == AgentStatus.COMPLETED
        # Keys + FKs come from the catalog even with no profiled columns.
        model = result.artifacts["logical_model"]
        assert model.entity("d_adviser").keys("surrogate")[0].name == "AdviserID"

    @pytest.mark.asyncio
    async def test_execute_missing_catalog_fails(self, agent):
        ctx = AgentContext(workflow_id="wf", artifacts={})
        result = await agent.execute("Build", ctx)
        assert result.status == AgentStatus.FAILED
