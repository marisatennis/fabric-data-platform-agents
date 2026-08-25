"""Typed discovery evidence reaches the structural catalogue families (#58344)."""

from datetime import date

from data_platform_agents.discovery.agents import (
    ExtractedCatalogItem,
    apply_structural_items,
)
from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    EngagementMeta,
    QuestionnaireCitation,
    RequirementsCatalog,
)


def _catalog() -> RequirementsCatalog:
    return RequirementsCatalog(frontmatter=CatalogFrontmatter(
        template_version="0.2", template_type="requirements-catalog",
        engagement=EngagementMeta(client="Kingsway", project="Retail",
                                  start_date=date(2026, 6, 1)),
        phase="sources_quality",
    ))


def _item(section: str, payload: dict, ref: str = "Q4.7") -> ExtractedCatalogItem:
    return ExtractedCatalogItem(id="CAT-1", section=section, payload=payload,
                                citation=QuestionnaireCitation(ref=ref))


OWNER = {"name": "TBD", "role": "stakeholder"}


def test_source_restatements_converge_and_accumulate_evidence():
    source = {
        "id": "S-999", "name": "Vista POS",
        "business_owner": OWNER, "technical_owner": OWNER, "data_owner": OWNER,
    }
    cat, _ = apply_structural_items(_catalog(), [_item("sources", source)])
    cat, report = apply_structural_items(cat, [_item("sources", source, "Q4.8")])

    assert [s.id for s in cat.sources] == ["S-001"]
    assert [c.ref for c in cat.sources[0].source] == ["Q4.7", "Q4.8"]
    assert report.added == []
    assert report.merged == [("S-001", "questionnaire")]


def test_all_structural_families_have_a_deterministic_input_path():
    items = [
        _item("sources", {"id": "S-9", "name": "POS", "business_owner": OWNER,
                          "technical_owner": OWNER, "data_owner": OWNER}),
        _item("data_quality_findings", {"id": "DQ-9", "source_id": "S-001",
              "issue": "Duplicate order lines", "severity": "high", "owner": OWNER,
              "remediation": "Deduplicate on order and line"}),
        _item("silver_entities", {"id": "SE-9", "name": "orders", "grain": "order",
              "data_owner": OWNER}),
        _item("facts", {"name": "f_sales_line", "grain": "order line", "owner": OWNER}),
        _item("dimensions", {"id": "D-9", "name": "d_store", "grain": "store",
              "data_owner": OWNER}),
        _item("metrics", {"id": "M-9", "name": "Net revenue",
              "definition": "Sales excluding VAT", "metric_owner": OWNER,
              "fact_name": "f_sales_line"}),
        _item("nfrs", {"id": "NFR-9", "category": "Freshness",
              "requirement": "Trading data ready daily", "target": "07:00", "owner": OWNER}),
    ]
    cat, report = apply_structural_items(_catalog(), items)

    assert [len(cat.sources), len(cat.data_quality_findings), len(cat.silver_entities),
            len(cat.facts), len(cat.dimensions), len(cat.facts[0].metrics), len(cat.nfrs)] == [1] * 7
    assert report.dropped == []
    assert {cat.sources[0].id, cat.data_quality_findings[0].id,
            cat.silver_entities[0].id, cat.dimensions[0].id,
            cat.facts[0].metrics[0].id, cat.nfrs[0].id} == {
                "S-001", "DQ-001", "SE-001", "D-001", "M-001", "NFR-001"
            }


def test_invalid_structural_payload_is_visible_not_silently_lost():
    cat, report = apply_structural_items(
        _catalog(), [_item("dimensions", {"id": "D-9", "name": "Store"})]
    )
    assert cat.dimensions == []
    assert len(report.dropped) == 1
    assert "invalid structural dimensions candidate" in report.dropped[0].reason


def test_repeat_in_same_batch_does_not_consume_an_id():
    first = {"id": "S-9", "name": "POS", "business_owner": OWNER,
             "technical_owner": OWNER, "data_owner": OWNER}
    second = {**first, "name": "Inventory"}
    cat, _ = apply_structural_items(
        _catalog(), [_item("sources", first), _item("sources", first),
                     _item("sources", second)]
    )
    assert [source.id for source in cat.sources] == ["S-001", "S-002"]


def test_metric_waits_for_a_later_fact_then_attaches():
    metric = _item("metric", {"id": "M-9", "name": "Net revenue",
                   "definition": "Sales excluding VAT", "fact_name": "f_sales_line"})
    cat, _ = apply_structural_items(_catalog(), [metric])
    assert len(cat.metrics) == 1

    fact = _item("fact", {"name": "f_sales_line", "grain": "order line"})
    cat, _ = apply_structural_items(cat, [fact])
    assert cat.metrics == []
    assert [m.id for m in cat.facts[0].metrics] == ["M-001"]


def test_pending_metrics_participate_in_next_id_allocation():
    first = _item("metric", {"id": "M-9", "name": "Net revenue",
                  "fact_name": "f_sales_line"})
    cat, _ = apply_structural_items(_catalog(), [first])
    second = _item("metric", {"id": "M-9", "name": "Gross margin",
                   "fact_name": "f_sales_line"}, ref="Q4.8")
    cat, _ = apply_structural_items(cat, [second])
    assert [metric.id for metric in cat.metrics] == ["M-001", "M-002"]


def test_named_relationships_resolve_to_durable_ids():
    items = [
        _item("source", {"name": "Vista POS"}),
        _item("silver_entity", {"name": "sales_order", "grain": "order",
                                "source_names": ["Vista POS"]}),
        _item("data_quality_finding", {"source_name": "Vista POS",
              "issue": "Duplicate lines", "severity": "high"}),
        _item("dimension", {"name": "d_order", "grain": "order",
                            "source_silver_entity_name": "sales_order"}),
        _item("fact", {"name": "f_sales", "grain": "order line",
                       "source_silver_entity_names": ["sales_order"]}),
    ]
    cat, report = apply_structural_items(_catalog(), items)
    assert report.dropped == []
    assert cat.silver_entities[0].sources == ["S-001"]
    assert cat.data_quality_findings[0].source_id == "S-001"
    assert cat.dimensions[0].source_silver_entity == "SE-001"
    assert cat.facts[0].source_silver_entities == ["SE-001"]


def test_identifier_and_prose_metric_names_converge():
    fact = _item("fact", {"name": "f_sales_line", "grain": "order line"})
    snake = _item("metric", {"name": "net_revenue", "fact_name": "f_sales_line"})
    prose = _item("metric", {"name": "Net Revenue", "fact_name": "f_sales_line"},
                  ref="Q4.8")
    cat, report = apply_structural_items(_catalog(), [fact, snake, prose])
    assert len(cat.facts[0].metrics) == 1
    assert report.merged == [("M-001", "questionnaire")]


def test_fact_name_variants_at_the_same_grain_converge():
    first = _item("fact", {"name": "f_sales", "grain": "order line"})
    second = _item("fact", {"name": "f_sales_order_line", "grain": "order line"},
                   ref="Q4.8")
    cat, report = apply_structural_items(_catalog(), [first, second])
    assert len(cat.facts) == 1
    assert report.merged == [("f_sales_line", "questionnaire")]


def test_compound_orderline_fact_alias_converges():
    first = _item("fact", {"name": "f_sales", "grain": "order line"})
    second = _item("fact", {"name": "f_sales_orderline", "grain": "order line"},
                   ref="Q4.8")
    cat, _ = apply_structural_items(_catalog(), [first, second])
    assert [fact.name for fact in cat.facts] == ["f_sales_line"]


def test_metric_fact_alias_attaches_pending_metric():
    metric = _item("metric", {"name": "stockouts", "fact_name": "f_stock_snapshot_daily"})
    fact = _item("fact", {"name": "f_stock_snapshot", "grain": "store SKU day"})
    cat, _ = apply_structural_items(_catalog(), [metric, fact])
    assert cat.metrics == []
    assert [item.name for item in cat.facts[0].metrics] == ["stockouts"]


def test_metric_aliases_converge_within_fact():
    items = [
        _item("fact", {"name": "f_sales", "grain": "order line"}),
        _item("metric", {"name": "units", "fact_name": "f_sales"}),
        _item("metric", {"name": "Units sold", "fact_name": "f_sales"}, ref="Q4.8"),
    ]
    cat, report = apply_structural_items(_catalog(), items)
    assert len(cat.facts[0].metrics) == 1
    assert report.merged == [("M-001", "questionnaire")]


def test_metric_qualifiers_converge_to_business_measure():
    items = [
        _item("fact", {"name": "f_sales", "grain": "order line"}),
        _item("metric", {"name": "gross_margin", "fact_name": "f_sales"}),
        _item("metric", {"name": "Gross margin by category", "fact_name": "f_sales"},
              ref="Q4.8"),
        _item("metric", {"name": "discount_amount", "fact_name": "f_sales"}),
        _item("metric", {"name": "Markdown spend by category", "fact_name": "f_sales"},
              ref="Q4.8"),
    ]
    cat, _ = apply_structural_items(_catalog(), items)
    assert [metric.name for metric in cat.facts[0].metrics] == [
        "gross_margin", "discount_amount",
    ]


def test_sourced_dimension_recovers_missing_silver_entity_from_fact_lineage():
    items = [
        _item("source", {"name": "Vista POS"}),
        _item("silver_entity", {"name": "pos_order_line", "grain": "order line",
                                "source_names": ["Vista POS"]}),
        _item("fact", {"name": "f_sales", "grain": "order line",
                       "source_silver_entity_names": ["pos_order_line"],
                       "conformed_dimensions": ["d_customer"]}),
        _item("dimension", {"name": "d_customer", "grain": "customer"}),
    ]
    cat, _ = apply_structural_items(_catalog(), items)
    assert [(entity.name, entity.sources) for entity in cat.silver_entities] == [
        ("pos_order_line", ["S-001"]), ("customer", ["S-001"]),
    ]
    assert cat.dimensions[0].source_silver_entity == "SE-002"


def test_derived_date_and_channel_dimensions_do_not_invent_silver_entities():
    items = [
        _item("dimension", {"name": "d_date", "grain": "date"}),
        _item("dimension", {"name": "d_channel", "grain": "channel"}),
    ]
    cat, _ = apply_structural_items(_catalog(), items)
    assert cat.silver_entities == []


def test_concise_source_alias_resolves_unambiguously():
    items = [
        _item("source", {"name": "Vista / Web Checkout Order Store"}),
        _item("source", {"name": "Property Store List SharePoint"}, ref="Q4.8"),
        _item("silver_entity", {"name": "pos_order_line", "grain": "order line",
                                "source_names": ["Vista POS"]}),
    ]
    cat, report = apply_structural_items(_catalog(), items)
    assert report.dropped == []
    assert cat.silver_entities[0].sources == ["S-001"]


def test_source_cadence_and_feed_restatements_converge_but_datasets_do_not():
    items = [
        _item("source", {"name": "StockRoom stock snapshot"}),
        _item("source", {"name": "StockRoom nightly stock snapshot"}, ref="Q4.8"),
        _item("source", {"name": "StockRoom receipts feed"}, ref="Q4.9"),
    ]
    cat, _ = apply_structural_items(_catalog(), items)
    assert [source.name for source in cat.sources] == [
        "StockRoom stock snapshot", "StockRoom receipts feed",
    ]


def test_concise_source_restatement_merges_when_alias_is_unambiguous():
    items = [
        _item("source", {"name": "Vista POS"}),
        _item("source", {"name": "Web Checkout"}, ref="Q4.8"),
        _item("source", {"name": "POS"}, ref="Q4.9"),
    ]
    cat, _ = apply_structural_items(_catalog(), items)
    assert [source.name for source in cat.sources] == ["Vista POS", "Web Checkout"]


def test_ambiguous_alias_is_not_guessed():
    items = [
        _item("source", {"name": "Store Sales"}),
        _item("source", {"name": "Store Inventory"}, ref="Q4.8"),
        _item("silver_entity", {"name": "store", "grain": "store",
                                "source_names": ["Store"]}),
    ]
    cat, _ = apply_structural_items(_catalog(), items)
    assert cat.silver_entities[0].sources == []


def test_human_scd_and_business_key_shapes_normalize():
    item = _item("silver_entity", {
        "name": "product", "grain": "SKU validity period",
        "business_key": "sku + valid_from", "scd": "SCD2 on price and cost",
    })
    cat, report = apply_structural_items(_catalog(), [item])
    assert report.dropped == []
    assert cat.silver_entities[0].business_key == ["sku", "valid_from"]
    assert cat.silver_entities[0].scd == "scd2"


def test_later_evidence_enriches_incomplete_structure_without_overwriting_known_values():
    early = _item("silver_entity", {"name": "product", "grain": "TBD"})
    later = _item("silver_entity", {
        "name": "product", "grain": "SKU validity period", "business_key": "sku",
        "scd": "SCD2 on price and cost", "source_names": ["Merlin"],
    }, ref="Q4.8")
    source = _item("source", {"name": "Merlin Product Master"})
    cat, report = apply_structural_items(_catalog(), [source, early, later])
    entity = cat.silver_entities[0]
    assert entity.grain == "SKU validity period"
    assert entity.business_key == ["sku"]
    assert entity.scd == "scd2"
    assert entity.sources == ["S-001"]
    assert len(entity.source) == 2
    assert report.merged == [("SE-001", "questionnaire")]
