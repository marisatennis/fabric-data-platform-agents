"""Shared fixtures for the modelling suite tests (#56410–13).

Synthetic source systems, built to resemble the real Meridian engagement so the
modelling agents are exercised against realistic shapes rather than toys:

* ``crm``       — advisers + contacts (PII, a planted orphan region)
* ``custodian`` — AUM snapshots (the fact source; planted null + orphan product)
* ``reference`` — product + region dimension sources

Each is an in-memory SQLite database behind a read-only ``SqliteSourceConnector``
— no live Fabric, no ``az login`` needed. A ``FabricSourceConnector`` (real
Fabric schemas + data) is the production sibling of the same protocol.
"""

from __future__ import annotations

import sqlite3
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
from data_platform_agents.modelling.profiling import (
    SqliteSourceConnector,
    profile_source,
)

# ---- CRM source (advisers + contacts) -------------------------------------
# Planted issues: null email/phone (contact 3/4), a duplicate name (contact 5),
# and one contact referencing a non-existent adviser (ADV-999).
_CONTACTS = [
    (1, "Alex", "Hardy", "alex.hardy@example.com", "+44 20 7946 0011", "ADV-001", "active"),
    (2, "Sam", "Okafor", "sam.okafor@example.com", "+44 20 7946 0022", "ADV-002", "active"),
    (3, "Jo", "Nguyen", None, "+44 20 7946 0033", "ADV-001", "active"),
    (4, "Pat", "Silva", "pat.silva@example.com", None, "ADV-999", "inactive"),
    (5, "Alex", "Hardy", "lee.brooks@example.com", "+44 20 7946 0055", None, "active"),
]
_ADVISERS = [
    ("ADV-001", "Dana Fields", "LON", "2019-04-01"),
    ("ADV-002", "Rui Costa", "MAN", "2021-09-15"),
    ("ADV-003", "Nia Bell", "BRI", "2023-01-10"),
]

# ---- Custodian source (the AUM fact source) -------------------------------
# Planted issues: null AUM (row 5), and one snapshot on a product (P-XX) that
# doesn't exist in the reference product table (the NO_PRODUCT pattern).
_AUM_SNAPSHOTS = [
    (1, "ADV-001", "P-EQ", "2026-01-31", 1_000_000.0, "2026-02-01T02:00:00"),
    (2, "ADV-001", "P-FI", "2026-01-31", 500_000.0, "2026-02-01T02:00:00"),
    (3, "ADV-002", "P-EQ", "2026-01-31", 750_000.0, "2026-02-01T02:00:00"),
    (4, "ADV-003", "P-XX", "2026-01-31", 250_000.0, "2026-02-01T02:00:00"),
    (5, "ADV-002", "P-FI", "2026-01-31", None, "2026-02-01T02:00:00"),
]

# ---- Reference source (conformed-dimension sources) -----------------------
_PRODUCTS = [
    ("P-EQ", "Global Equity Fund", "Equity"),
    ("P-FI", "Sterling Fixed Income Fund", "Fixed Income"),
]
_REGIONS = [
    ("LON", "London"),
    ("MAN", "Manchester"),
    ("BRI", "Bristol"),
]


def _connect(ddl: list[str], inserts: list[tuple[str, list]]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    for statement in ddl:
        conn.execute(statement)
    for sql, rows in inserts:
        conn.executemany(sql, rows)
    conn.commit()
    return conn


# ---- connections ----------------------------------------------------------


@pytest.fixture
def crm_connection() -> sqlite3.Connection:
    conn = _connect(
        [
            """CREATE TABLE contact (
                contact_id  INTEGER NOT NULL, first_name TEXT NOT NULL,
                last_name TEXT NOT NULL, email TEXT, phone TEXT,
                adviser_ref TEXT, status TEXT NOT NULL)""",
            """CREATE TABLE adviser (
                adviser_ref TEXT NOT NULL, adviser_name TEXT NOT NULL,
                region_code TEXT NOT NULL, joined_date TEXT NOT NULL)""",
        ],
        [
            ("INSERT INTO contact VALUES (?, ?, ?, ?, ?, ?, ?)", _CONTACTS),
            ("INSERT INTO adviser VALUES (?, ?, ?, ?)", _ADVISERS),
        ],
    )
    yield conn
    conn.close()


@pytest.fixture
def custodian_connection() -> sqlite3.Connection:
    conn = _connect(
        [
            """CREATE TABLE aum_snapshot (
                snapshot_id INTEGER NOT NULL, adviser_ref TEXT NOT NULL,
                product_code TEXT NOT NULL, month_end TEXT NOT NULL,
                aum_value REAL, last_modified_date TEXT NOT NULL)""",
        ],
        [("INSERT INTO aum_snapshot VALUES (?, ?, ?, ?, ?, ?)", _AUM_SNAPSHOTS)],
    )
    yield conn
    conn.close()


@pytest.fixture
def reference_connection() -> sqlite3.Connection:
    conn = _connect(
        [
            """CREATE TABLE product (
                product_code TEXT NOT NULL, product_name TEXT NOT NULL,
                asset_class TEXT NOT NULL)""",
            """CREATE TABLE region (
                region_code TEXT NOT NULL, region_name TEXT NOT NULL)""",
        ],
        [
            ("INSERT INTO product VALUES (?, ?, ?)", _PRODUCTS),
            ("INSERT INTO region VALUES (?, ?)", _REGIONS),
        ],
    )
    yield conn
    conn.close()


# ---- connectors -----------------------------------------------------------


@pytest.fixture
def crm_source(crm_connection: sqlite3.Connection) -> SqliteSourceConnector:
    return SqliteSourceConnector(crm_connection, system_name="crm")


@pytest.fixture
def custodian_source(custodian_connection: sqlite3.Connection) -> SqliteSourceConnector:
    return SqliteSourceConnector(custodian_connection, system_name="custodian")


@pytest.fixture
def reference_source(reference_connection: sqlite3.Connection) -> SqliteSourceConnector:
    return SqliteSourceConnector(reference_connection, system_name="reference")


@pytest.fixture
def crm_fk_hints() -> list[tuple[str, str, str, str]]:
    return [("contact", "adviser_ref", "adviser", "adviser_ref")]


@pytest.fixture
def meridian_profiles(crm_source, custodian_source, reference_source):
    """Profile reports for all three source systems — the Modeller's input."""
    return [
        profile_source(crm_source),
        profile_source(custodian_source),
        profile_source(reference_source),
    ]


# ---- catalog --------------------------------------------------------------


@pytest.fixture
def owner() -> Owner:
    return Owner(name="Dana Fields", role="Data Owner", email="dana.fields@example.com")


@pytest.fixture
def catalog(owner: Owner) -> RequirementsCatalog:
    """Approved-shaped catalog for Meridian: 3 sources, 2 silver entities,
    3 conformed dimensions, and the AUM fact with one metric."""
    return RequirementsCatalog(
        frontmatter=CatalogFrontmatter(
            template_version="0.2",
            template_type="requirements-catalog",
            engagement=EngagementMeta(
                client="Meridian Asset Management",
                project="Wealth Data Platform",
                start_date=date(2026, 1, 1),
            ),
            phase="design_refinement",
        ),
        sources=[
            Source(
                id="S-001",
                name="Meridian CRM",
                business_owner=owner,
                technical_owner=owner,
                data_owner=owner,
            ),
            Source(
                id="S-002",
                name="Custodian AUM Feed",
                business_owner=owner,
                technical_owner=owner,
                data_owner=owner,
            ),
            Source(
                id="S-003",
                name="Reference Data",
                business_owner=owner,
                technical_owner=owner,
                data_owner=owner,
            ),
        ],
        silver_entities=[
            SilverEntity(
                id="SE-001",
                name="adviser",
                grain="one row per adviser",
                business_key=["adviser_ref"],
                scd="scd2",
                data_owner=owner,
                sources=["S-001"],
            ),
            SilverEntity(
                id="SE-002",
                name="aum_snapshot",
                grain="one row per adviser per product per month",
                business_key=["snapshot_id"],
                data_owner=owner,
                sources=["S-002"],
            ),
        ],
        dimensions=[
            Dimension(
                id="D-001",
                name="d_adviser",
                grain="one row per adviser",
                scd="scd2",
                source_silver_entity="SE-001",
                data_owner=owner,
            ),
            Dimension(
                id="D-002",
                name="d_product",
                grain="one row per product",
                scd="scd1",
                data_owner=owner,
            ),
            Dimension(
                id="D-003",
                name="d_region",
                grain="one row per region",
                scd="scd1",
                data_owner=owner,
            ),
        ],
        facts=[
            Fact(
                name="f_aum_snapshot",
                grain="one row per adviser per product per month",
                source_silver_entities=["SE-002"],
                conformed_dimensions=["d_adviser", "d_product", "d_region"],
                owner=owner,
                metrics=[
                    Metric(
                        id="M-001",
                        name="AUM",
                        definition="Assets under management at month end",
                        metric_owner=owner,
                    ),
                ],
            ),
        ],
    )
