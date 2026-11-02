"""Tests for the SourceToTargetMapper (#56413).

Renders the Meridian logical model into mapping .md files and checks they match
the template contract the build suite's MappingParser expects.
"""

from __future__ import annotations

import pytest

from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.modelling.agents.mapper import SourceToTargetMapper
from data_platform_agents.modelling.logical import build_logical_model
from data_platform_agents.modelling.mapping import render_all
from data_platform_agents.modelling.mapping_spec_render import render_spec


@pytest.fixture
def model(catalog, meridian_profiles):
    return build_logical_model(catalog, meridian_profiles)


@pytest.fixture
def files(model, catalog):
    return {mf.entity_id: mf for mf in render_all(model, catalog)}


class TestRendering:
    def test_one_file_per_entity(self, files):
        assert set(files) == {"d_adviser", "d_product", "d_region", "f_aum_snapshot"}

    def test_paths(self, files):
        assert files["d_adviser"].path == "design/mapping/gold/d_adviser.md"


class TestDimensionMapping:
    def test_target_identifier_and_sections(self, files):
        md = files["d_adviser"].content
        assert "### gold.dimension.d_adviser" in md
        assert "#### Field Mapping" in md
        assert "#### Data Quality Rules" in md
        # Full field-mapping table header (the MappingParser contract).
        assert "| Source System | Source Table | Source Fields | Target Field |" in md
        assert "Natural Key" in md and "Partition Field" in md

    def test_every_column_is_a_field_row(self, model, files):
        adviser = model.entity("d_adviser")
        md = files["d_adviser"].content
        for col in adviser.columns:
            assert f"| {col.name} |" in md

    def test_natural_key_flagged_and_dq_rule(self, files):
        md = files["d_adviser"].content
        # The natural key row carries "| Yes |" and a not_null DQ rule.
        assert "AdviserNaturalID" in md
        assert "`AdviserNaturalID` — `not_null` → `reject`" in md

    def test_dimension_is_full_load(self, files):
        # Dimensions have no watermark → Full load.
        assert "- Full" in files["d_adviser"].content


class TestFactMapping:
    def test_target_and_incremental(self, files):
        md = files["f_aum_snapshot"].content
        assert "### gold.fact.f_aum_snapshot" in md
        assert "- Incremental --> [LastModifiedDate]" in md

    def test_foreign_key_lineage(self, files):
        md = files["f_aum_snapshot"].content
        assert "(lookup d_adviser.AdviserID)" in md
        assert "| FK_AdviserID |" in md

    def test_measure_row(self, model, files):
        fact = model.entity("f_aum_snapshot")
        measure = next(c for c in fact.columns if c.measure)
        assert f"| {measure.name} |" in files["f_aum_snapshot"].content


class TestMapperAgent:
    @pytest.fixture
    def agent(self, mock_runtime):
        return SourceToTargetMapper(mock_runtime)

    @pytest.mark.asyncio
    async def test_execute_renders_silver_and_gold(self, agent, model, catalog):
        ctx = AgentContext(
            workflow_id="wf",
            artifacts={"logical_model": model, "catalog": catalog},
        )
        result = await agent.execute("Render mappings", ctx)
        assert result.status == AgentStatus.COMPLETED
        files = result.artifacts["mapping_files"]
        paths = {mf.path for mf in files}
        # Gold docs for every entity...
        assert "design/mapping/gold/f_aum_snapshot.md" in paths
        # ...plus silver docs the old renderer never produced.
        assert any(p.startswith("design/mapping/silver/") for p in paths)
        assert result.output["count"] == len(files) > 4
        package = result.artifacts["mapping_package"]
        specs = package.specs
        assert package.package_version == "1.0"
        assert result.output["mapping_specs"] == len(specs) == len(files)
        assert {spec.target_id for spec in specs} == {
            target
            for target in (
                "gold.dimension.d_adviser",
                "gold.dimension.d_product",
                "gold.dimension.d_region",
                "gold.fact.f_aum_snapshot",
            )
        } | {
            spec.target_id for spec in specs if spec.layer == "silver"
        }
        for spec, mapping_file in zip(specs, files, strict=True):
            projection = render_spec(spec)
            assert mapping_file.path == projection.path
            assert mapping_file.content == projection.content
        # The gold fact now carries its transformation design.
        fact_md = next(mf for mf in files if mf.entity_id == "f_aum_snapshot").content
        assert "#### Stage Chain" in fact_md
        assert "#### Join Graph" in fact_md
        fact_spec = package.spec_for("gold.fact.f_aum_snapshot")
        assert fact_spec is not None
        assert fact_md == render_spec(fact_spec).content

    @pytest.mark.asyncio
    async def test_execute_missing_inputs_fails(self, agent, catalog):
        ctx = AgentContext(workflow_id="wf", artifacts={"catalog": catalog})
        result = await agent.execute("Render", ctx)
        assert result.status == AgentStatus.FAILED
