"""End-to-end modelling pipeline (#56410).

Chains the three agents through their BaseAgent contracts — SourceProfiler →
Modeller → SourceToTargetMapper — passing artifacts along exactly as a workflow
would, to prove the discovery→build bridge holds end to end against the
synthetic Meridian sources.
"""

from __future__ import annotations

import pytest

from data_platform_agents.core.base_agent import AgentContext
from data_platform_agents.modelling.agents import (
    Modeller,
    SourceProfiler,
    SourceToTargetMapper,
)


@pytest.mark.asyncio
async def test_modelling_pipeline_end_to_end(
    mock_runtime, catalog, crm_source, crm_fk_hints, meridian_profiles
):
    # 1. Profile a source → enriched catalog + data-quality findings.
    profiler = SourceProfiler(mock_runtime)
    prof = await profiler.execute(
        "Profile the CRM",
        AgentContext(
            workflow_id="wf",
            artifacts={
                "catalog": catalog,
                "source_id": "S-001",
                "connector": crm_source,
                "foreign_key_hints": crm_fk_hints,
            },
        ),
    )
    assert prof.success
    enriched_catalog = prof.artifacts["catalog"]
    assert len(enriched_catalog.data_quality_findings) == 1  # the planted orphan

    # 2. Model the enriched catalog against the profiled schemas.
    modeller = Modeller(mock_runtime)
    modelled = await modeller.execute(
        "Build the logical model",
        AgentContext(
            workflow_id="wf",
            artifacts={"catalog": enriched_catalog, "profiles": meridian_profiles},
        ),
    )
    assert modelled.success
    model = modelled.artifacts["logical_model"]
    assert len(model.entities) == 4

    # 3. Render the mapping files the build suite consumes.
    mapper = SourceToTargetMapper(mock_runtime)
    mapped = await mapper.execute(
        "Render mappings",
        AgentContext(
            workflow_id="wf",
            artifacts={"logical_model": model, "catalog": enriched_catalog},
        ),
    )
    assert mapped.success
    files = {mf.entity_id: mf for mf in mapped.artifacts["mapping_files"]}
    # Gold docs for every logical entity...
    assert {"d_adviser", "d_product", "d_region", "f_aum_snapshot"} <= set(files)
    # ...plus a silver design doc per silver entity (the old mapper produced none).
    assert any(mf.path.startswith("design/mapping/silver/")
               for mf in mapped.artifacts["mapping_files"])

    # The output is grounded in the profiled data: the adviser mapping carries a
    # column that only exists because we profiled the real crm.adviser table.
    assert "AdviserName" in files["d_adviser"].content
    # And the fact mapping carries its transformation design: incremental load,
    # the FK-resolution lookup, a populated stage chain, and its Kimball type.
    fact_md = files["f_aum_snapshot"].content
    assert "- Incremental --> [LastModifiedDate]" in fact_md
    assert "- lookup:" in fact_md
    assert "d_adviser" in fact_md
    assert "#### Stage Chain" in fact_md
    assert "Gold fact table containing" in fact_md
