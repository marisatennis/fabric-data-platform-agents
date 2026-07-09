"""Fixtures for the planning suite tests.

A small retail catalogue with TWO facts that share conformed dimensions
(store, product) — so the tests exercise multiple data-product epics and the
shared-dimension behaviour — plus a fake ADO client for the gated creation.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    EngagementMeta,
    Fact,
    Metric,
    Owner,
    RequirementsCatalog,
)
from data_platform_agents.modelling.mapping import MappingFile


@pytest.fixture
def owner() -> Owner:
    return Owner(name="Priya Shah", role="Data Owner", email="priya.shah@example.com")


@pytest.fixture
def catalog(owner: Owner) -> RequirementsCatalog:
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
        facts=[
            Fact(
                name="f_sales_line",
                grain="one row per order line",
                conformed_dimensions=["d_store", "d_product", "d_customer"],
                owner=owner,
                metrics=[
                    Metric(id="M-001", name="Net revenue",
                           definition="Revenue net of discounts", metric_owner=owner),
                ],
            ),
            Fact(
                name="f_stock_snapshot",
                grain="one row per store per product per day",
                conformed_dimensions=["d_store", "d_product"],
                owner=owner,
                metrics=[
                    Metric(id="M-002", name="Stock on hand",
                           definition="Units on hand at snapshot", metric_owner=owner),
                ],
            ),
        ],
    )


@pytest.fixture
def mapping_files() -> list[MappingFile]:
    return [
        MappingFile(path=f"design/mapping/gold/{e}.md", content="...", entity_id=e)
        for e in ("f_sales_line", "d_store", "d_product", "d_customer", "f_stock_snapshot")
    ]


class FakeADOClient:
    """Records create_work_item calls; returns objects with incrementing ids."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self._next = 1000

    def create_work_item(self, title, work_item_type="User Story", description=None,
                         area_path=None, tags=None, parent_id=None, **kwargs):
        self._next += 1
        self.calls.append({
            "id": self._next, "title": title, "type": work_item_type,
            "parent_id": parent_id, "area_path": area_path, "tags": tags,
            "description": description,
        })
        return SimpleNamespace(id=self._next)


@pytest.fixture
def fake_ado() -> FakeADOClient:
    return FakeADOClient()
