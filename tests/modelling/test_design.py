"""Tests for the transformation-design engine (#56413).

Grounded in the Kingsway retail shapes: multi-source facts (the case the old
builder silently dropped), fact/dimension typing, FK-resolution joins, and
stage-by-stage pseudocode.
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
    Source,
)
from data_platform_agents.modelling.design import (
    build_transformation_design,
    classify_dimension_type,
    classify_fact_type,
    verify_design_against_schema,
)
from data_platform_agents.modelling.logical import build_logical_model
from data_platform_agents.modelling.mapping import render_design
from data_platform_agents.modelling.profiling import SourceProfileReport
from data_platform_agents.modelling.profiling.profiler import ColumnProfile, TableProfile


@pytest.fixture
def owner() -> Owner:
    return Owner(name="Priya Shah", role="Data Owner", email="priya@example.com")


@pytest.fixture
def retail_catalog(owner: Owner) -> RequirementsCatalog:
    """A trimmed Kingsway-shaped catalog: two multi-source facts, five dims."""
    return RequirementsCatalog(
        frontmatter=CatalogFrontmatter(
            template_version="0.2", template_type="requirements-catalog",
            engagement=EngagementMeta(client="Kingsway", project="Retail",
                                      start_date=date(2026, 1, 1)),
            phase="design_refinement",
        ),
        sources=[
            Source(id="S-001", name="Vista POS", business_owner=owner,
                   technical_owner=owner, data_owner=owner),
            Source(id="S-002", name="Merlin PIM", business_owner=owner,
                   technical_owner=owner, data_owner=owner),
            Source(id="S-003", name="Store SharePoint", business_owner=owner,
                   technical_owner=owner, data_owner=owner),
            Source(id="S-004", name="Stockroom WMS", business_owner=owner,
                   technical_owner=owner, data_owner=owner),
        ],
        silver_entities=[
            SilverEntity(id="SE-001", name="pos_order", grain="one row per order",
                         business_key=["order_id"], data_owner=owner, sources=["S-001"]),
            SilverEntity(id="SE-002", name="pos_order_line",
                         grain="one row per order line", business_key=["order_line_id"],
                         data_owner=owner, sources=["S-001"]),
            SilverEntity(id="SE-003", name="product",
                         grain="one row per SKU per validity period (SCD2)", scd="scd2",
                         business_key=["sku"], dedup_rule="keep latest updated_at",
                         data_owner=owner, sources=["S-002"]),
            SilverEntity(id="SE-004", name="store", grain="one row per store", scd="scd1",
                         business_key=["store_id"], data_owner=owner, sources=["S-003"]),
            SilverEntity(id="SE-006", name="stock_snapshot",
                         grain="one row per store per SKU per snapshot day",
                         business_key=["store_id", "sku", "snapshot_date"],
                         data_owner=owner, sources=["S-004"]),
            SilverEntity(id="SE-007", name="stock_receipt",
                         grain="one row per delivery line", business_key=["receipt_id"],
                         data_owner=owner, sources=["S-004"]),
        ],
        dimensions=[
            Dimension(id="D-001", name="d_store", grain="one row per store", scd="scd1",
                      source_silver_entity="SE-004", data_owner=owner),
            Dimension(id="D-002", name="d_product", grain="one row per SKU", scd="scd2",
                      source_silver_entity="SE-003", data_owner=owner),
            Dimension(id="D-003", name="d_customer", grain="one row per customer",
                      scd="scd1", data_owner=owner),
            Dimension(id="D-004", name="d_date", grain="one row per day", scd="none",
                      data_owner=owner),
        ],
        facts=[
            Fact(name="f_sales_line",
                 grain="one row per order line (transaction fact)",
                 source_silver_entities=["SE-001", "SE-002"],
                 conformed_dimensions=["d_store", "d_product", "d_customer", "d_date"],
                 owner=owner,
                 metrics=[Metric(id="M-001", name="Net revenue",
                                 definition="takings ex VAT", metric_owner=owner)]),
            Fact(name="f_stock_snapshot",
                 grain="one row per store per SKU per day (periodic snapshot fact)",
                 source_silver_entities=["SE-006", "SE-007"],
                 conformed_dimensions=["d_store", "d_product", "d_date"],
                 owner=owner,
                 metrics=[Metric(id="M-002", name="Units on hand",
                                 definition="count", metric_owner=owner)]),
        ],
    )


@pytest.fixture
def design(retail_catalog):
    model = build_logical_model(retail_catalog, None)
    return build_transformation_design(retail_catalog, model, None)


class TestFactTypeClassifier:
    @pytest.mark.parametrize("grain,expected", [
        ("one row per order line (transaction fact)", "transaction"),
        ("one row per order line per day", "transaction"),
        ("one row per store per SKU per day (periodic snapshot fact)", "periodic_snapshot"),
        ("one row per account per month snapshot", "periodic_snapshot"),
        ("balance as of period end", "periodic_snapshot"),
        ("one row per order milestone (accumulating snapshot)", "accumulating_snapshot"),
        ("one row per store per promotion (factless)", "factless"),
        ("one row per sale", "transaction"),  # measured default
    ])
    def test_grain_classification(self, grain, expected):
        assert classify_fact_type(grain, has_metrics=True) == expected

    def test_no_metrics_is_factless(self):
        assert classify_fact_type("one row per event", has_metrics=False) == "factless"


class TestDimensionTypeClassifier:
    def test_conformed_when_shared(self, retail_catalog):
        # d_store is used by both facts.
        assert classify_dimension_type("d_store", retail_catalog.facts) == "conformed"

    def test_standalone_when_single_fact(self, retail_catalog):
        # d_customer is used only by f_sales_line.
        assert classify_dimension_type("d_customer", retail_catalog.facts) == "standalone"

    def test_dimension_source_falls_back_to_matching_silver_name(self, retail_catalog, owner):
        retail_catalog.silver_entities.append(SilverEntity(
            id="SE-005", name="customer", grain="one row per customer",
            business_key=["customer_id"], data_owner=owner, sources=["S-001"],
        ))
        model = build_logical_model(retail_catalog, None)
        design = build_transformation_design(retail_catalog, model, None)

        customer = design.gold_for("d_customer")
        assert customer.sources[0].silver_entity == "SE-005"


class TestMultiSourceFacts:
    def test_both_sources_kept(self, design):
        """The bug the old builder had: only source_silver_entities[0] survived."""
        fact = design.gold_for("f_sales_line")
        assert [r.silver_entity for r in fact.sources] == ["SE-001", "SE-002"]
        assert fact.is_multi_source

    def test_profiled_shared_key_beats_primary_entity_key(self, retail_catalog):
        sales = next(f for f in retail_catalog.facts if f.name == "f_sales_line")
        sales.source_silver_entities = ["SE-002", "SE-001"]
        profiles = [
            _profile("pos", "pos_order_line", ["order_line_id", "order_id", "sku"]),
            _profile("pos", "pos_order", ["order_id", "store_id", "customer_id"]),
        ]

        design = build_transformation_design(
            retail_catalog, build_logical_model(retail_catalog, None), profiles
        )

        edge = design.gold_for("f_sales_line").join_graph[0]
        assert edge.left == "f0.order_id"
        assert edge.right == "f1.order_id"
        assert not edge.inferred

    def test_consolidation_join_emitted(self, design):
        fact = design.gold_for("f_sales_line")
        assert len(fact.join_graph) == 1
        assert fact.join_graph[0].inferred  # honestly flagged

    def test_fact_type_on_design(self, design):
        assert design.gold_for("f_sales_line").fact_type == "transaction"
        assert design.gold_for("f_stock_snapshot").fact_type == "periodic_snapshot"

    def test_periodic_snapshot_gets_aggregate_stage(self, design):
        snap = design.gold_for("f_stock_snapshot")
        assert any(s.kind == "aggregate" for s in snap.stage_chain)
        assert not any(
            s.kind == "aggregate" for s in design.gold_for("f_sales_line").stage_chain
        )


class TestFKResolution:
    def test_one_lookup_per_conformed_dimension(self, design):
        fact = design.gold_for("f_sales_line")
        dims = {fk.dimension for fk in fact.fk_resolutions}
        assert dims == {"d_store", "d_product", "d_customer", "d_date"}

    def test_lookup_uses_dimension_business_key(self, design):
        fk = next(fk for fk in design.gold_for("f_sales_line").fk_resolutions
                  if fk.dimension == "d_store")
        assert fk.dim_natural_key == "store_id"  # from SE-004 business_key
        assert fk.inferred

    def test_lookup_stage_per_fk(self, design):
        fact = design.gold_for("f_sales_line")
        lookups = [s for s in fact.stage_chain if s.kind == "lookup"]
        assert len(lookups) == len(fact.fk_resolutions)


class TestSilverDesign:
    def test_scd2_entity_gets_history_stage(self, design):
        product = design.silver_for("SE-003")
        assert any(s.kind == "scd_history" for s in product.stage_chain)

    def test_composite_key_dedupe(self, design):
        snap = design.silver_for("SE-006")
        dedupe = next(s for s in snap.stage_chain if s.kind == "dedupe")
        assert dedupe.natural_keys == ["store_id", "sku", "snapshot_date"]

    def test_every_silver_entity_designed(self, design, retail_catalog):
        assert {s.silver_entity for s in design.silver} == {
            se.id for se in retail_catalog.silver_entities
        }

    def test_explicit_source_system_controls_routing(self, retail_catalog):
        catalog = retail_catalog.model_copy(deep=True)
        catalog.sources[1].source_system = "product_master"
        model = build_logical_model(catalog, None)
        design = build_transformation_design(catalog, model, None)
        product = design.silver_for("SE-003")
        assert product.source_system == "product_master"
        assert product.sources[0].table.startswith("bronze.product_master.")


def _profile(system: str, table: str, columns: list[str]) -> SourceProfileReport:
    cols = [ColumnProfile(name=c, data_type="TEXT", declared_nullable=True,
                          total=10, null_count=0, distinct_count=10) for c in columns]
    return SourceProfileReport(
        system_name=system,
        tables=[TableProfile(table=table, row_count=10, sampled=False, columns=cols)],
    )


class TestVerifyAgainstSchema:
    @pytest.fixture
    def profiles(self):
        # Real columns exist for store/sku/customer/order_id; NOT for a bare "date".
        return [
            _profile("pos", "orders",
                     ["order_id", "store_id", "customer_id", "channel", "order_datetime"]),
            _profile("pos", "order_lines", ["order_line_id", "order_id", "sku", "quantity"]),
        ]

    def test_existing_keys_are_confirmed(self, design, profiles):
        verified, report = verify_design_against_schema(design, profiles)
        fact = verified.gold_for("f_sales_line")
        # store_id / sku / customer_id keys exist → no longer inferred.
        by_dim = {fk.dimension: fk for fk in fact.fk_resolutions}
        assert not by_dim["d_store"].inferred
        assert not by_dim["d_product"].inferred
        assert any("store_id" in v for v in report["verified"])

    def test_missing_key_stays_inferred(self, design, profiles):
        verified, report = verify_design_against_schema(design, profiles)
        fact = verified.gold_for("f_sales_line")
        # d_date's guessed key is "date", which is not a profiled column.
        date_fk = next(fk for fk in fact.fk_resolutions if fk.dimension == "d_date")
        assert date_fk.inferred
        assert any("date" in u for u in report["unresolved"])

    def test_missing_silver_natural_key_is_reported(self, design, profiles):
        broken = design.model_copy(deep=True)
        product = broken.silver_for("SE-003")
        for stage in product.stage_chain:
            if stage.natural_keys:
                stage.natural_keys = ["invented_product_key"]
        _, report = verify_design_against_schema(broken, profiles)
        assert any("natural key `invented_product_key`" in item
                   for item in report["unresolved"])

    def test_empty_silver_natural_key_is_reported(self, design, profiles):
        broken = design.model_copy(deep=True)
        product = broken.silver_for("SE-003")
        for stage in product.stage_chain:
            stage.natural_keys = []
        _, report = verify_design_against_schema(broken, profiles)
        assert any("silver product: natural key is missing" in item
                   for item in report["unresolved"])

    def test_no_profiles_is_noop(self, design):
        verified, report = verify_design_against_schema(design, None)
        assert verified == design
        assert report == {"verified": [], "unresolved": []}

    def test_consolidation_join_confirmed(self, design, profiles):
        # f_sales_line consolidates on order_id, which exists in both pos tables.
        verified, _ = verify_design_against_schema(design, profiles)
        edge = verified.gold_for("f_sales_line").join_graph[0]
        assert not edge.inferred
        assert edge.left == "f0.order_id"
        assert edge.right == "f1.order_id"


class TestRenderDesign:
    def test_silver_and_gold_docs(self, retail_catalog, design):
        model = build_logical_model(retail_catalog, None)
        files = render_design(model, retail_catalog, design)
        paths = {f.path for f in files}
        assert "design/mapping/silver/vista/pos_order.md" in paths
        assert "design/mapping/gold/f_sales_line.md" in paths

    def test_gold_doc_has_populated_join_graph_and_stages(self, retail_catalog, design):
        model = build_logical_model(retail_catalog, None)
        files = render_design(model, retail_catalog, design)
        md = next(f for f in files if f.entity_id == "f_sales_line").content
        assert "Gold fact table (transaction)" in md
        assert "consolidate:" in md              # multi-source join rendered
        assert "lookup `FK_StoreID`" in md       # FK resolution rendered
        assert "`join_sources` (join)" in md     # stage chain pseudocode

    def test_silver_doc_has_stage_chain(self, retail_catalog, design):
        model = build_logical_model(retail_catalog, None)
        files = render_design(model, retail_catalog, design)
        md = next(f for f in files if f.entity_id == "SE-003").content  # product, scd2
        assert "silver.merlin.product" in md
        assert "`scd_history`" in md
