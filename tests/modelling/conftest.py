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


# ---- Retail sources (cross-source + new detection classes, #58353/#58354) --
# A miniature of the Kingsway fixture, sized so every planted defect's exact
# counts are checkable in a test. Two *separate* source systems so the orphan
# checks genuinely cross a connector boundary — the shape that was structurally
# invisible before #58353.
#
#   pos.order_lines  → product_master.products  (cross-source orphan SKU)
#   pos.orders       → store_master.stores      (cross-source orphan store)
#   product_master.products.sku                 (duplicate natural key)
#   inventory.stock_daily.qty_on_hand           (clustered negatives + clustered null)
#
# Decoys that MUST NOT be flagged: order_lines.quantity carries distributed
# negatives (the returns convention), and stock_daily has a genuine zero-stock.

# product_master: SKU-0002 appears twice (a stale re-import) — a duplicate
# natural key. SKU-0001/0003/0004 are unique. category_id is a clean within-
# source FK to categories.
_RETAIL_PRODUCTS = [
    ("SKU-0001", "Aurora Lamp", "CAT-01", "2026-01-01"),
    ("SKU-0002", "Basalt Mug", "CAT-02", "2026-01-01"),
    ("SKU-0003", "Cirrus Throw", "CAT-01", "2026-01-01"),
    ("SKU-0002", "Basalt Mug", "CAT-02", "2026-06-10"),  # stale duplicate
    ("SKU-0004", "Delta Wrap", "CAT-02", "2026-01-01"),
]
_RETAIL_CATEGORIES = [
    ("CAT-01", "Lighting"),
    ("CAT-02", "Homeware"),
]

# store_master: three stores — ST-0011 (the store trading in POS + inventory) is
# deliberately ABSENT, so it orphans from both other systems.
_RETAIL_STORES = [
    ("ST-0001", "Oxford Street", "London"),
    ("ST-0002", "Trafford", "Manchester"),
    ("ST-0006", "Buchanan", "Glasgow"),
]

# pos.orders: O-5 trades at ST-0011 (orphan store). channel/store_id are clean
# grouping columns.
_RETAIL_ORDERS = [
    ("O-1", "ST-0001", "store", "CU-1"),
    ("O-2", "ST-0002", "online", "CU-2"),
    ("O-3", "ST-0001", "store", "CU-1"),
    ("O-4", "ST-0006", "store", "CU-3"),
    ("O-5", "ST-0011", "store", "CU-2"),  # ST-0011 absent from store_master
]

# pos.order_lines: SKU-9998/9999 are discontinued SKUs the product master no
# longer lists (cross-source orphan — 2 rows). Five lines are returns
# (quantity = -1, negative line_total), spread across four different orders —
# the POS-returns convention, NOT a defect. Their negative line_totals all
# "cluster" on quantity = -1, which is exactly the numeric-locus trap the domain
# detector must refuse to fire on.
_RETAIL_ORDER_LINES = [
    ("L-01", "O-1", "SKU-0001", 2, 20.00),
    ("L-02", "O-1", "SKU-0002", 1, 8.00),
    ("L-03", "O-2", "SKU-0003", 1, 15.00),
    ("L-04", "O-2", "SKU-9998", 1, 12.00),    # orphan SKU
    ("L-05", "O-3", "SKU-9999", 3, 30.00),    # orphan SKU
    ("L-06", "O-3", "SKU-0001", -1, -20.00),  # return (legit negative)
    ("L-07", "O-4", "SKU-0004", -1, -9.00),   # return (legit negative)
    ("L-08", "O-4", "SKU-0002", 1, 8.00),
    ("L-09", "O-5", "SKU-0003", -1, -15.00),  # return (legit negative)
    ("L-10", "O-5", "SKU-0001", -1, -20.00),  # return (legit negative)
    ("L-11", "O-1", "SKU-0004", -1, -9.00),   # return (legit negative)
    ("L-12", "O-2", "SKU-0002", 1, 8.00),
]

# inventory.stock_daily: qty_on_hand carries
#   * 6 negative rows, ALL at ST-0006 (clustered domain violation), and
#   * 5 null rows, ALL on 2026-06-21 (clustered low-rate null),
# against a body of clean positive rows (and one genuine zero stockout).
def _retail_stock_daily() -> list[tuple]:
    rows: list[tuple] = []
    dates = ["2026-06-20", "2026-06-21", "2026-06-22", "2026-06-23"]
    stores = ["ST-0001", "ST-0002", "ST-0006"]
    skus = ["SKU-0001", "SKU-0002", "SKU-0003", "SKU-0004", "SKU-0005"]
    for d in dates:
        for s in stores:
            for k in skus:
                if d == "2026-06-21" and s == "ST-0002" and k in skus[:5]:
                    qty = None  # 5 clustered nulls: the ST-0002 job failed 06-21
                elif s == "ST-0006" and k in {"SKU-0001", "SKU-0002"}:
                    qty = -3  # 6 clustered negatives: Glasgow shrinkage, no floor
                elif s == "ST-0001" and k == "SKU-0005":
                    qty = 0  # genuine stockout — NOT a defect
                else:
                    qty = 25
                rows.append((d, s, k, qty))
    return rows


@pytest.fixture
def product_master_connection() -> sqlite3.Connection:
    conn = _connect(
        [
            """CREATE TABLE products (
                sku TEXT NOT NULL, product_name TEXT NOT NULL,
                category_id TEXT NOT NULL, updated_at TEXT NOT NULL)""",
            """CREATE TABLE categories (
                category_id TEXT NOT NULL, category_name TEXT NOT NULL)""",
        ],
        [
            ("INSERT INTO products VALUES (?, ?, ?, ?)", _RETAIL_PRODUCTS),
            ("INSERT INTO categories VALUES (?, ?)", _RETAIL_CATEGORIES),
        ],
    )
    yield conn
    conn.close()


@pytest.fixture
def store_master_connection() -> sqlite3.Connection:
    conn = _connect(
        [
            """CREATE TABLE stores (
                store_id TEXT NOT NULL, store_name TEXT NOT NULL,
                region TEXT NOT NULL)""",
        ],
        [("INSERT INTO stores VALUES (?, ?, ?)", _RETAIL_STORES)],
    )
    yield conn
    conn.close()


@pytest.fixture
def pos_connection() -> sqlite3.Connection:
    conn = _connect(
        [
            """CREATE TABLE orders (
                order_id TEXT NOT NULL, store_id TEXT NOT NULL,
                channel TEXT NOT NULL, customer_id TEXT NOT NULL)""",
            """CREATE TABLE order_lines (
                order_line_id TEXT NOT NULL, order_id TEXT NOT NULL,
                sku TEXT NOT NULL, quantity INTEGER NOT NULL,
                line_total REAL NOT NULL)""",
        ],
        [
            ("INSERT INTO orders VALUES (?, ?, ?, ?)", _RETAIL_ORDERS),
            ("INSERT INTO order_lines VALUES (?, ?, ?, ?, ?)", _RETAIL_ORDER_LINES),
        ],
    )
    yield conn
    conn.close()


@pytest.fixture
def inventory_connection() -> sqlite3.Connection:
    conn = _connect(
        [
            """CREATE TABLE stock_daily (
                snapshot_date TEXT NOT NULL, store_id TEXT NOT NULL,
                sku TEXT NOT NULL, qty_on_hand INTEGER)""",
        ],
        [("INSERT INTO stock_daily VALUES (?, ?, ?, ?)", _retail_stock_daily())],
    )
    yield conn
    conn.close()


@pytest.fixture
def product_master_source(product_master_connection) -> SqliteSourceConnector:
    return SqliteSourceConnector(product_master_connection, system_name="product_master")


@pytest.fixture
def store_master_source(store_master_connection) -> SqliteSourceConnector:
    return SqliteSourceConnector(store_master_connection, system_name="store_master")


@pytest.fixture
def pos_source(pos_connection) -> SqliteSourceConnector:
    return SqliteSourceConnector(pos_connection, system_name="pos")


@pytest.fixture
def inventory_source(inventory_connection) -> SqliteSourceConnector:
    return SqliteSourceConnector(inventory_connection, system_name="inventory")


@pytest.fixture
def retail_sources(
    pos_source, product_master_source, store_master_source, inventory_source
) -> dict[str, SqliteSourceConnector]:
    """All four retail source systems keyed by system name."""
    return {
        "pos": pos_source,
        "product_master": product_master_source,
        "store_master": store_master_source,
        "inventory": inventory_source,
    }


@pytest.fixture
def retail_source(owner: "Owner") -> Source:
    """A catalog Source to attach retail findings to."""
    return Source(
        id="S-100", name="Vista POS", business_owner=owner,
        technical_owner=owner, data_owner=owner,
    )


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
            Source(id="S-001", name="Meridian CRM", business_owner=owner,
                   technical_owner=owner, data_owner=owner),
            Source(id="S-002", name="Custodian AUM Feed", business_owner=owner,
                   technical_owner=owner, data_owner=owner),
            Source(id="S-003", name="Reference Data", business_owner=owner,
                   technical_owner=owner, data_owner=owner),
        ],
        silver_entities=[
            SilverEntity(id="SE-001", name="adviser", grain="one row per adviser",
                         business_key=["adviser_ref"], scd="scd2", data_owner=owner,
                         sources=["S-001"]),
            SilverEntity(id="SE-002", name="aum_snapshot",
                         grain="one row per adviser per product per month",
                         business_key=["snapshot_id"], data_owner=owner,
                         sources=["S-002"]),
        ],
        dimensions=[
            Dimension(id="D-001", name="d_adviser", grain="one row per adviser",
                      scd="scd2", source_silver_entity="SE-001", data_owner=owner),
            Dimension(id="D-002", name="d_product", grain="one row per product",
                      scd="scd1", data_owner=owner),
            Dimension(id="D-003", name="d_region", grain="one row per region",
                      scd="scd1", data_owner=owner),
        ],
        facts=[
            Fact(
                name="f_aum_snapshot",
                grain="one row per adviser per product per month",
                source_silver_entities=["SE-002"],
                conformed_dimensions=["d_adviser", "d_product", "d_region"],
                owner=owner,
                metrics=[
                    Metric(id="M-001", name="AUM",
                           definition="Assets under management at month end",
                           metric_owner=owner),
                ],
            ),
        ],
    )
