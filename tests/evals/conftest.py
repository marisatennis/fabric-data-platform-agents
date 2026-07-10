"""A golden retail catalogue for the eval-diff tests."""

from __future__ import annotations

from datetime import date

import pytest

from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    DataQualityFinding,
    Dimension,
    EngagementMeta,
    Fact,
    Metric,
    Owner,
    RequirementsCatalog,
    SilverEntity,
    Source,
)


@pytest.fixture
def owner() -> Owner:
    return Owner(name="Priya Shah", role="Data Owner", email="priya.shah@example.com")


@pytest.fixture
def golden(owner: Owner) -> RequirementsCatalog:
    return RequirementsCatalog(
        frontmatter=CatalogFrontmatter(
            template_version="0.2",
            template_type="requirements-catalog",
            engagement=EngagementMeta(
                client="Kingsway Retail Group",
                project="Retail Data Platform",
                start_date=date(2026, 1, 1),
            ),
            phase="design_refinement",
        ),
        sources=[
            Source(id="S-001", name="POS", business_owner=owner, technical_owner=owner,
                   data_owner=owner, contains_pii=True, data_classification="confidential"),
            Source(id="S-002", name="Product master", business_owner=owner,
                   technical_owner=owner, data_owner=owner, contains_pii=False,
                   data_classification="internal"),
            Source(id="S-003", name="Store master", business_owner=owner,
                   technical_owner=owner, data_owner=owner),
        ],
        silver_entities=[
            SilverEntity(id="SE-001", name="sales_line", grain="one row per order line",
                         business_key=["order_line_id"], data_owner=owner, sources=["S-001"]),
            SilverEntity(id="SE-002", name="store", grain="one row per store",
                         business_key=["store_id"], scd="scd2", data_owner=owner,
                         sources=["S-003"]),
        ],
        dimensions=[
            Dimension(id="D-001", name="d_store", grain="one row per store", scd="scd2",
                      source_silver_entity="SE-002", data_owner=owner),
            Dimension(id="D-002", name="d_product", grain="one row per product", scd="scd1",
                      data_owner=owner),
        ],
        facts=[
            Fact(name="f_sales_line", grain="one row per order line",
                 conformed_dimensions=["d_store", "d_product", "d_customer"],
                 source_silver_entities=["SE-001"], owner=owner,
                 metrics=[Metric(id="M-001", name="Net revenue",
                                 definition="Revenue net of discounts", metric_owner=owner)]),
        ],
        data_quality_findings=[
            DataQualityFinding(id="DQ-001", source_id="S-001", issue="null customer_id",
                               severity="high", owner=owner, remediation="backfill"),
            DataQualityFinding(id="DQ-002", source_id="S-002", issue="dup SKUs",
                               severity="medium", owner=owner, remediation="dedupe"),
        ],
    )
