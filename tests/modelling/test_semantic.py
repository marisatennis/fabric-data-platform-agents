"""Tests for the semantic-model engine (#56413).

The load-bearing property: additivity follows the fact TYPE. A transaction-fact
measure is additive; a periodic-snapshot balance is semi-additive (summable
across every dimension except time). Ratios / cross-fact / multi-measure
arithmetic are `derived` and flagged inferred.
"""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    Dimension,
    EngagementMeta,
    Fact,
    Metric,
    Owner,
    RequirementsCatalog,
    SilverEntity,
)
from data_platform_agents.modelling.design import build_transformation_design
from data_platform_agents.modelling.logical import build_logical_model
from data_platform_agents.modelling.semantic import (
    build_measures_for_fact,
    build_semantic_model,
)


@pytest.fixture
def owner() -> Owner:
    return Owner(name="Priya Shah", role="Data Owner", email="priya@example.com")


def _metric(mid: str, name: str, definition: str, owner: Owner) -> Metric:
    return Metric(id=mid, name=name, definition=definition, metric_owner=owner)


class TestAggregationInference:
    def test_sum_is_default_additive(self, owner):
        fact = Fact(name="f_sales", grain="one row per line (transaction fact)",
                    owner=owner,
                    metrics=[_metric("M-001", "Net revenue", "Gross takings ex VAT", owner)])
        m = build_measures_for_fact(fact, "transaction")[0]
        assert m.aggregation == "sum"
        assert m.additivity == "additive"
        assert m.expression == "SUM(f_sales[net_revenue])"
        assert not m.inferred

    def test_slash_in_prose_is_not_derived(self, owner):
        # "return/exchange" must NOT trip the derived heuristic.
        fact = Fact(name="f_sales", grain="transaction fact", owner=owner,
                    metrics=[_metric("M-001", "Units sold",
                                     "Sum of quantity, including negative return/exchange lines",
                                     owner)])
        m = build_measures_for_fact(fact, "transaction")[0]
        assert m.aggregation == "sum"
        assert not m.derived

    def test_count_with_filter(self, owner):
        fact = Fact(name="f_stock", grain="periodic snapshot fact", owner=owner,
                    metrics=[_metric("M-001", "Stockout count",
                                     "Daily count of positions with qty_on_hand = 0 at close",
                                     owner)])
        m = build_measures_for_fact(fact, "periodic_snapshot")[0]
        assert m.aggregation == "count"
        assert m.filter == "qty_on_hand = 0"
        assert "CALCULATE(COUNTROWS(f_stock)" in m.expression

    def test_ratio_is_derived_and_inferred(self, owner):
        fact = Fact(name="f_stock", grain="periodic snapshot fact", owner=owner,
                    metrics=[_metric("M-001", "Days of cover",
                                     "Stock on hand ÷ average daily units sold over the "
                                     "trailing 28 days (from f_sales)", owner)])
        m = build_measures_for_fact(fact, "periodic_snapshot")[0]
        assert m.aggregation == "derived"
        assert m.additivity == "non_additive"
        assert m.inferred  # expression left as the definition, needs confirmation

    def test_minus_between_measures_is_derived(self, owner):
        fact = Fact(name="f_sales", grain="transaction fact", owner=owner,
                    metrics=[_metric("M-001", "Gross margin",
                                     "Net revenue minus (units × unit_cost)", owner)])
        m = build_measures_for_fact(fact, "transaction")[0]
        assert m.aggregation == "derived"


class TestAdditivityFromFactType:
    def test_snapshot_balance_is_semi_additive(self, owner):
        fact = Fact(name="f_stock", grain="periodic snapshot fact", owner=owner,
                    metrics=[_metric("M-001", "Stock on hand",
                                     "qty_on_hand closing position", owner)])
        m = build_measures_for_fact(fact, "periodic_snapshot")[0]
        assert m.additivity == "semi_additive"
        assert "LASTDATE" in m.expression      # point-in-time over time
        assert m.inferred                       # semi-additive → confirm

    def test_same_measure_on_transaction_is_additive(self, owner):
        fact = Fact(name="f_sales", grain="transaction fact", owner=owner,
                    metrics=[_metric("M-001", "Amount", "sum of amount", owner)])
        m = build_measures_for_fact(fact, "transaction")[0]
        assert m.additivity == "additive"
        assert "LASTDATE" not in m.expression


class TestSemanticModelBuild:
    @pytest.fixture
    def catalog(self, owner) -> RequirementsCatalog:
        return RequirementsCatalog(
            frontmatter=CatalogFrontmatter(
                template_version="0.2", template_type="requirements-catalog",
                engagement=EngagementMeta(client="K", project="R",
                                          start_date=date(2026, 1, 1)),
                phase="design_refinement"),
            silver_entities=[
                SilverEntity(id="SE-001", name="store", grain="one per store",
                             business_key=["store_id"], data_owner=owner, sources=[]),
            ],
            dimensions=[
                Dimension(id="D-001", name="d_store", grain="one per store", scd="scd1",
                          source_silver_entity="SE-001", data_owner=owner),
            ],
            facts=[
                Fact(name="f_sales", grain="one row per line (transaction fact)",
                     conformed_dimensions=["d_store"], owner=owner,
                     metrics=[_metric("M-001", "Net revenue", "sum of revenue", owner)]),
            ],
        )

    def test_measures_and_relationships_built(self, catalog):
        model = build_logical_model(catalog, None)
        design = build_transformation_design(catalog, model, None)
        sm = build_semantic_model(catalog, model, design)
        assert len(sm.measures_for("f_sales")) == 1
        # one relationship: f_sales → d_store
        rels = sm.relationships_for("f_sales")
        assert rels and rels[0].to_table == "d_store"
        assert rels[0].cross_filter == "single" and rels[0].active

    def test_semantic_section_rendered_on_fact_doc(self, catalog):
        from data_platform_agents.modelling.mapping import render_design
        model = build_logical_model(catalog, None)
        design = build_transformation_design(catalog, model, None)
        sm = build_semantic_model(catalog, model, design)
        files = render_design(model, catalog, design, sm)
        fact_md = next(f for f in files if f.entity_id == "f_sales").content
        assert "#### Semantic Model" in fact_md
        assert "**Measures**" in fact_md
        assert "**Relationships**" in fact_md
        assert "SUM(f_sales[net_revenue])" in fact_md
        # dimension docs get no semantic section
        dim_md = next(f for f in files if f.entity_id == "d_store").content
        assert "#### Semantic Model" not in dim_md
