"""The Modeller decides the model from requirements (#58356) — M1.

The Modeller used to transcribe ``catalog.facts``; under the discovery/modelling
split it must *derive* them. These tests pin the reasoning:

- metrics measured at the same grain collapse into ONE fact (the "one model for
  multiple requirements" Maria asked for) — not a fact per metric;
- a dimension referenced by two or more facts is recognised as **conformed** —
  the reuse that makes it one model rather than a star per report;
- every decision records *why* (basis + provenance), because for a KPMG
  deliverable the reasoning is the product;
- the floor is conservative: it never invents a dimension from a noun fragment.
  A missed slice is a review item; a wrong ``d_sales`` corrupts the star.
"""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.core.base_agent import AgentContext, AgentStatus
from data_platform_agents.discovery.schemas.catalog import (
    CatalogFrontmatter,
    EngagementMeta,
    Fact,
    Metric,
    Owner,
    RequirementsCatalog,
    UseCase,
    UserStory,
)
from data_platform_agents.modelling.agents.modeller import Modeller
from data_platform_agents.modelling.derivation import derive_structural_model

TEST_OWNER = Owner(name="Example Owner", role="Data Owner", email="owner@example.com")


def _fm():
    return CatalogFrontmatter(
        template_version="0.2",
        template_type="requirements-catalog",
        engagement=EngagementMeta(
            client="Example Retailer", project="Analytics", start_date=date(2026, 6, 1)
        ),
        phase="design_refinement",
    )


def _metric(mid, name, definition, placement=None):
    return Metric(
        id=mid, name=name, definition=definition, metric_owner=TEST_OWNER, placement=placement
    )


def _catalog(metrics, stories=(), use_cases=()):
    # metrics are bundled into a throwaway fact (current schema nests them);
    # derivation reads them out and re-decides the structure.
    seed = Fact(name="f_seed", grain="mixed", owner=TEST_OWNER, metrics=list(metrics))
    return RequirementsCatalog(
        frontmatter=_fm(), facts=[seed], use_cases=list(use_cases), user_stories=list(stories)
    )


STOCK = [
    _metric("M-001", "Stock on hand", "Units on hand per store per day", "stock snapshot"),
    _metric("M-002", "Stockout count", "Stockouts per store per day", "stock snapshot"),
    _metric("M-003", "Days of cover", "Days of cover per store per day", "stock snapshot"),
]
SALES = [
    _metric("M-004", "Net revenue", "Net revenue per order line", "sales line"),
    _metric("M-005", "Units sold", "Units sold per order line by product", "sales line"),
]


class TestConsolidation:
    def test_metrics_sharing_a_grain_become_one_fact(self):
        """Three stock metrics measured per store per day → ONE fact, not three."""
        ds = derive_structural_model(_catalog(STOCK))
        assert len(ds.facts) == 1
        assert sorted(m.id for m in ds.facts[0].metrics) == ["M-001", "M-002", "M-003"]

    def test_distinct_grains_become_distinct_facts(self):
        ds = derive_structural_model(_catalog(STOCK + SALES))
        assert len(ds.facts) == 2
        by_name = {f.name: {m.id for m in f.metrics} for f in ds.facts}
        assert {"M-001", "M-002", "M-003"} in by_name.values()
        assert {"M-004", "M-005"} in by_name.values()

    def test_rationale_records_the_consolidation(self):
        ds = derive_structural_model(_catalog(STOCK))
        fr = ds.rationale.facts[0]
        assert fr.consolidates_metrics == ["M-001", "M-002", "M-003"]
        assert "3 metrics" in fr.rationale


class TestFactTyping:
    def test_a_snapshot_grain_is_typed_periodic_snapshot(self):
        ds = derive_structural_model(_catalog(STOCK))
        assert ds.facts[0].name == "f_stock_snapshot"
        assert ds.rationale.facts[0].fact_type == "periodic_snapshot"

    def test_a_non_snapshot_measured_grain_is_a_transaction(self):
        ds = derive_structural_model(_catalog(SALES))
        assert ds.rationale.facts[0].fact_type == "transaction"


class TestDimensions:
    def test_snapshot_gets_a_date_dimension(self):
        ds = derive_structural_model(_catalog(STOCK))
        assert "d_date" in ds.facts[0].conformed_dimensions

    def test_a_dimension_used_by_two_facts_is_conformed(self):
        """The reuse story: d_store serves both stock and sales."""
        stories = [
            UserStory(
                id="US-001",
                story="daily stock view by store",
                use_case="UC-001",
                owner=TEST_OWNER,
                linked_metrics=["M-001", "M-002", "M-003"],
            ),
            UserStory(
                id="US-002",
                story="sales by store and product",
                use_case="UC-002",
                owner=TEST_OWNER,
                linked_metrics=["M-004", "M-005"],
            ),
        ]
        ucs = [
            UseCase(
                id="UC-001", title="Stock", audience="a", sponsor=TEST_OWNER, success_criteria="x"
            ),
            UseCase(
                id="UC-002", title="Sales", audience="b", sponsor=TEST_OWNER, success_criteria="y"
            ),
        ]
        ds = derive_structural_model(_catalog(STOCK + SALES, stories, ucs))
        d_store = next(d for d in ds.rationale.dimensions if d.dimension_name == "d_store")
        assert d_store.dimension_type == "conformed"
        assert len(d_store.referenced_by_facts) == 2

    def test_no_junk_dimensions_from_noun_fragments(self):
        """'per order line', 'net revenue' must NOT mint d_line / d_sales /
        d_units — a wrong dimension is worse than a missing one."""
        ds = derive_structural_model(_catalog(SALES))
        names = {d.name for d in ds.dimensions}
        assert not (names & {"d_line", "d_sales", "d_units", "d_order", "d_revenue"})

    def test_curated_nouns_are_recognised(self):
        ds = derive_structural_model(_catalog(SALES))
        assert "d_product" in {d.name for d in ds.dimensions}


class TestProvenanceAndReview:
    def test_placement_is_explicit_basis(self):
        ds = derive_structural_model(_catalog(STOCK))
        assert ds.rationale.facts[0].grain_basis == "explicit"
        assert ds.rationale.inferred_count == 0

    def test_grain_read_only_from_prose_is_inferred(self):
        """No placement — the grain was guessed from text, so it's a review item."""
        metrics = [_metric("M-010", "Stock on hand", "units on hand per store per day")]
        ds = derive_structural_model(_catalog(metrics))
        assert ds.rationale.facts[0].grain_basis == "inferred"
        assert ds.rationale.inferred_count >= 1

    def test_provenance_carries_metric_and_story_ids(self):
        stories = [
            UserStory(
                id="US-001",
                story="daily stock by store",
                use_case="UC-001",
                owner=TEST_OWNER,
                linked_metrics=["M-001"],
            )
        ]
        ucs = [
            UseCase(
                id="UC-001", title="Stock", audience="a", sponsor=TEST_OWNER, success_criteria="x"
            )
        ]
        ds = derive_structural_model(_catalog(STOCK, stories, ucs))
        prov = ds.rationale.facts[0].provenance
        assert "M-001" in prov.metrics
        assert "US-001" in prov.user_stories
        assert "UC-001" in prov.use_cases

    def test_citations_are_counted_through(self):
        from data_platform_agents.discovery.schemas.common import TranscriptCitation

        m = _metric("M-020", "Stock on hand", "units per store per day", "stock snapshot")
        m.source.append(
            TranscriptCitation(
                sharepoint_url="https://example.invalid/a.vtt",
                timestamp="00:01:02",
                quote="stock every morning",
            )
        )
        ds = derive_structural_model(_catalog([m]))
        assert ds.rationale.facts[0].provenance.citations == 1


class TestModellerIntegration:
    @pytest.mark.asyncio
    async def test_modeller_derives_when_no_facts_present(self, mock_runtime):
        """The split scenario: a requirements-only catalogue still yields a model."""
        cat = RequirementsCatalog(frontmatter=_fm())
        cat = cat.model_copy(
            update={
                "facts": [
                    Fact(name="f_seed", grain="mixed", owner=TEST_OWNER, metrics=STOCK + SALES)
                ]
            }
        )
        # strip to requirements-only by moving metrics out of a "real" fact:
        agent = Modeller(mock_runtime)
        result = await agent.execute(
            "model it",
            AgentContext(
                workflow_id="w1",
                artifacts={"catalog": _catalog(STOCK + SALES)},
                metadata={"derive_structure": True},
            ),
        )
        assert result.status == AgentStatus.COMPLETED
        assert "model_rationale" in result.artifacts
        assert result.output["derived_facts"] == 2

    @pytest.mark.asyncio
    async def test_existing_catalogue_with_facts_is_unchanged_by_default(self, mock_runtime):
        """Back-compat: a catalogue that already carries facts is transcribed,
        not re-derived, unless derive_structure is forced."""
        cat = RequirementsCatalog(
            frontmatter=_fm(),
            facts=[Fact(name="f_real", grain="one row per order line", owner=TEST_OWNER)],
        )
        agent = Modeller(mock_runtime)
        result = await agent.execute(
            "model it", AgentContext(workflow_id="w1", artifacts={"catalog": cat})
        )
        assert result.status == AgentStatus.COMPLETED
        assert "f_real" in result.output["facts"]
        assert "model_rationale" not in result.artifacts
