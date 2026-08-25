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
        assert finding.owner.name == "Dana Fields"  # source's data owner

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


class TestCrossSourceThroughAgent:
    """The agent must thread ``related_connectors`` into the profiler (#58353).

    A cross-source orphan is invisible unless the agent passes the other
    sources' connectors through, so this guards the wiring, not just the
    profiler function it delegates to.
    """

    @pytest.mark.asyncio
    async def test_execute_detects_cross_source_orphan_and_writes_finding(
        self, mock_runtime, catalog, pos_source, product_master_source,
        store_master_source, owner,
    ):
        from data_platform_agents.core.base_agent import AgentContext
        from data_platform_agents.discovery.schemas import Source

        # Give the catalog a source to attach the POS profile to.
        catalog.sources.append(
            Source(id="S-901", name="Vista POS", business_owner=owner,
                   technical_owner=owner, data_owner=owner)
        )
        agent = SourceProfiler(mock_runtime)
        ctx = AgentContext(
            workflow_id="wf-xsrc",
            artifacts={
                "catalog": catalog,
                "source_id": "S-901",
                "connector": pos_source,
                "foreign_key_hints": [
                    ("order_lines", "sku", "products", "sku", "pos", "product_master"),
                ],
                "related_connectors": {
                    "product_master": product_master_source,
                    "store_master": store_master_source,
                },
            },
        )
        result = await agent.execute("Profile S-901", ctx)
        assert result.status == AgentStatus.COMPLETED
        findings = result.artifacts["quality_findings"]
        orphan = [f for f in findings if "cross-source" in f.issue]
        assert orphan, "cross-source orphan finding should be emitted"
        assert "SKU-9998" in orphan[0].issue or "SKU-9999" in orphan[0].issue

    @pytest.mark.asyncio
    async def test_execute_without_related_connectors_skips_cross_source(
        self, mock_runtime, catalog, pos_source, owner,
    ):
        """No related connectors → the cross-source hint is silently dropped.

        Proves the feature degrades safely: a mis-configured run under-reports
        rather than crashing the whole profile.
        """
        from data_platform_agents.core.base_agent import AgentContext
        from data_platform_agents.discovery.schemas import Source

        catalog.sources.append(
            Source(id="S-901", name="Vista POS", business_owner=owner,
                   technical_owner=owner, data_owner=owner)
        )
        agent = SourceProfiler(mock_runtime)
        ctx = AgentContext(
            workflow_id="wf-xsrc",
            artifacts={
                "catalog": catalog,
                "source_id": "S-901",
                "connector": pos_source,
                "foreign_key_hints": [
                    ("order_lines", "sku", "products", "sku", "pos", "product_master"),
                ],
            },
        )
        result = await agent.execute("Profile S-901", ctx)
        assert result.status == AgentStatus.COMPLETED
        assert not [f for f in result.artifacts["quality_findings"] if "cross-source" in f.issue]
