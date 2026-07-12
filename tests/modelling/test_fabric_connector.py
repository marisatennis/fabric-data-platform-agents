"""Tests for FabricSourceConnector (#56411, source connectivity).

Uses a fake SQL client with the same `query(sql, params) -> list[dict]` shape as
the build suite's LakehouseQuery, so the connector — and profiling over it — is
verified without a live Fabric endpoint. Live validation happens later with
`az login` against a real workspace.
"""

from __future__ import annotations

import re

import pytest

from data_platform_agents.modelling.profiling import (
    FabricSourceConnector,
    profile_source,
)

_SCHEMAS = {
    "contact": [
        ("contact_id", "int", "NO"),
        ("first_name", "varchar", "NO"),
        ("last_name", "varchar", "NO"),
        ("email", "varchar", "YES"),
        ("phone", "varchar", "YES"),
        ("adviser_ref", "varchar", "YES"),
        ("status", "varchar", "NO"),
    ],
    "adviser": [
        ("adviser_ref", "varchar", "NO"),
        ("adviser_name", "varchar", "NO"),
        ("region_code", "varchar", "NO"),
    ],
}

_DATA = {
    "contact": [
        {"contact_id": 1, "first_name": "Alex", "last_name": "Hardy",
         "email": "alex@x.com", "phone": "+44 1", "adviser_ref": "ADV-001", "status": "active"},
        {"contact_id": 2, "first_name": "Sam", "last_name": "Okafor",
         "email": "sam@x.com", "phone": "+44 2", "adviser_ref": "ADV-002", "status": "active"},
        {"contact_id": 3, "first_name": "Jo", "last_name": "Nguyen",
         "email": None, "phone": "+44 3", "adviser_ref": "ADV-001", "status": "active"},
        {"contact_id": 4, "first_name": "Pat", "last_name": "Silva",
         "email": "pat@x.com", "phone": None, "adviser_ref": "ADV-999", "status": "inactive"},
        {"contact_id": 5, "first_name": "Alex", "last_name": "Hardy",
         "email": "lee@x.com", "phone": "+44 5", "adviser_ref": None, "status": "active"},
    ],
    "adviser": [
        {"adviser_ref": "ADV-001", "adviser_name": "Dana Fields", "region_code": "LON"},
        {"adviser_ref": "ADV-002", "adviser_name": "Rui Costa", "region_code": "MAN"},
        {"adviser_ref": "ADV-003", "adviser_name": "Nia Bell", "region_code": "BRI"},
    ],
}


class FakeFabricSQL:
    """Mimics LakehouseQuery.query against INFORMATION_SCHEMA + SELECT TOP."""

    def __init__(self, schemas, data):
        self._schemas = schemas
        self._data = data
        self.queries: list[tuple[str, tuple | None]] = []

    def query(self, sql, params=None):
        self.queries.append((sql, params))
        if "INFORMATION_SCHEMA.TABLES" in sql:
            return [{"TABLE_NAME": t} for t in sorted(self._schemas)]
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            _schema, table = params
            return [
                {"COLUMN_NAME": c, "DATA_TYPE": d, "IS_NULLABLE": n}
                for c, d, n in self._schemas[table]
            ]
        table = re.search(r"\[.*?\]\.\[(.*?)\]", sql).group(1)
        rows = self._data.get(table, [])
        top = re.search(r"TOP (\d+)", sql)
        return rows[: int(top.group(1))] if top else rows


@pytest.fixture
def fabric_source():
    return FabricSourceConnector(
        FakeFabricSQL(_SCHEMAS, _DATA), system_name="custodian_fabric"
    )


class TestConnector:
    def test_list_tables(self, fabric_source):
        assert fabric_source.list_tables() == ["adviser", "contact"]

    def test_schema_maps_nullability(self, fabric_source):
        schema = fabric_source.get_schema("contact")
        by_name = {c.name: c for c in schema.columns}
        assert by_name["contact_id"].nullable is False  # IS_NULLABLE = NO
        assert by_name["email"].nullable is True  # IS_NULLABLE = YES
        assert by_name["email"].data_type == "VARCHAR"

    def test_fetch_rows_all(self, fabric_source):
        assert len(fabric_source.fetch_rows("contact")) == 5

    def test_fetch_rows_limit_emits_select_top(self, fabric_source):
        rows = fabric_source.fetch_rows("contact", limit=2)
        assert len(rows) == 2
        client = fabric_source._query
        assert any("SELECT TOP 2" in sql for sql, _ in client.queries)

    def test_unknown_table_rejected(self, fabric_source):
        # Injection guard: unvalidated table names never reach a SELECT.
        with pytest.raises(ValueError):
            fabric_source.get_schema("contact; DROP TABLE adviser")


class TestProfilingOverFabric:
    """The point of the whole abstraction: the profiler runs unchanged over a
    Fabric-backed connector, just like over SQLite."""

    def test_profile_matches_expectations(self, fabric_source):
        report = profile_source(
            fabric_source,
            foreign_key_hints=[("contact", "adviser_ref", "adviser", "adviser_ref")],
        )
        contact = report.table("contact")
        assert contact.row_count == 5
        assert contact.column("email").null_count == 1
        assert contact.candidate_keys() == ["contact_id"]
        assert "email" in contact.column("email").pii_categories

        gap = report.referential_gaps[0]
        assert gap.orphan_count == 1  # ADV-999
        assert report.contains_pii is True
