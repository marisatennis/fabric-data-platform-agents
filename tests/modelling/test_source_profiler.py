"""Tests for the SourceProfiler agent (#56411).

Deterministic profiling + catalog enrichment, driven through the BaseAgent
`execute` contract against the synthetic CRM source.
"""

from __future__ import annotations

import pytest

from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.discovery.schemas import DataQualityFinding
from data_platform_agents.modelling.agents.source_profiler import SourceProfiler


@pytest.fixture
def agent(mock_runtime):
    return SourceProfiler(mock_runtime)


def _context(catalog, crm_source, crm_fk_hints, **artifacts):
    base = {
        "catalog": catalog,
        "source_id": "S-001",
        "connector": crm_source,
        "foreign_key_hints": crm_fk_hints,
    }
    base.update(artifacts)
    return AgentContext(workflow_id="wf-test", artifacts=base)


class TestProfileSourceItem:
    def test_enriches_source_volume_and_pii(self, agent, catalog, crm_source, crm_fk_hints):
        _report, enriched, _findings = agent.profile_source_item(
            catalog, "S-001", crm_source, foreign_key_hints=crm_fk_hints
        )
        assert enriched.volume.largest_table_rows == 5  # contact table
        assert enriched.contains_pii is True
        assert {"email", "phone", "name"} <= set(enriched.pii_categories)

    def test_derives_orphan_finding(self, agent, catalog, crm_source, crm_fk_hints):
        _report, _enriched, findings = agent.profile_source_item(
            catalog, "S-001", crm_source, foreign_key_hints=crm_fk_hints
        )
        # Only the orphaned-FK finding: CRM null rates (0.2) are below threshold.
        assert len(findings) == 1
        finding = findings[0]
        assert finding.source_id == "S-001"
        assert finding.severity == "high"  # 25% orphan rate
        assert "orphaned foreign key" in finding.issue
        assert finding.owner.name == "Example Owner"  # source's synthetic data owner

    def test_finding_ids_continue_existing_sequence(
        self, agent, catalog, crm_source, crm_fk_hints, owner
    ):
        catalog.data_quality_findings.append(
            DataQualityFinding(
                id="DQ-001",
                source_id="S-001",
                issue="pre-existing",
                severity="low",
                owner=owner,
                remediation="n/a",
            )
        )
        _r, _e, findings = agent.profile_source_item(
            catalog, "S-001", crm_source, foreign_key_hints=crm_fk_hints
        )
        assert findings[0].id == "DQ-002"

    def test_low_threshold_flags_null_columns(self, agent, catalog, crm_source):
        # Drop the threshold below the CRM's 0.2 null rate → null findings appear.
        _r, _e, findings = agent.profile_source_item(
            catalog, "S-001", crm_source, null_rate_threshold=0.1
        )
        null_issues = [f for f in findings if "null" in f.issue]
        assert null_issues  # email/phone/adviser_ref each ~20% null

    def test_unknown_source_raises(self, agent, catalog, crm_source):
        with pytest.raises(KeyError):
            agent.profile_source_item(catalog, "S-999", crm_source)


class TestExecute:
    @pytest.mark.asyncio
    async def test_execute_completes_and_updates_catalog(
        self, agent, catalog, crm_source, crm_fk_hints
    ):
        ctx = _context(catalog, crm_source, crm_fk_hints)
        result = await agent.execute("Profile S-001", ctx)

        assert result.status == AgentStatus.COMPLETED
        assert result.success
        assert result.output["source_id"] == "S-001"
        assert result.output["tables_profiled"] == 2
        assert len(result.output["quality_findings"]) == 1

        updated = result.artifacts["catalog"]
        # Original catalog untouched; the copy carries the new finding + enrichment.
        assert len(catalog.data_quality_findings) == 0
        assert len(updated.data_quality_findings) == 1
        assert updated.sources[0].contains_pii is True

    @pytest.mark.asyncio
    async def test_execute_missing_artifacts_fails(self, agent, catalog):
        ctx = AgentContext(workflow_id="wf", artifacts={"catalog": catalog})
        result = await agent.execute("Profile", ctx)
        assert result.status == AgentStatus.FAILED
        assert "requires" in result.error

    @pytest.mark.asyncio
    async def test_execute_unknown_source_fails(self, agent, catalog, crm_source):
        ctx = _context(catalog, crm_source, None, source_id="S-404")
        result = await agent.execute("Profile", ctx)
        assert result.status == AgentStatus.FAILED
        assert "S-404" in result.error
