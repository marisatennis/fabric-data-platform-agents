"""Shared fixtures for the modelling suite tests (#56410–13).

`crm_source` builds a synthetic source system — an in-memory SQLite database
shaped like a real CRM (contacts + advisers, with deliberately planted data
quality issues) — so the profiler and the agents can be exercised against
real-shaped data without any live source connection.
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from data_platform_agents.discovery.schemas import (
    CatalogFrontmatter,
    EngagementMeta,
    Owner,
    RequirementsCatalog,
    Source,
)
from data_platform_agents.modelling.profiling import SqliteSourceConnector

# One planted orphan (ADV-999) and planted nulls, so profiling has real
# findings to surface rather than a spotless toy table.
_CONTACTS = [
    (1, "Alex", "Hardy", "alex.hardy@example.com", "+44 20 7946 0011", "ADV-001", "active"),
    (2, "Sam", "Okafor", "sam.okafor@example.com", "+44 20 7946 0022", "ADV-002", "active"),
    (3, "Jo", "Nguyen", None, "+44 20 7946 0033", "ADV-001", "active"),          # null email
    (4, "Pat", "Silva", "pat.silva@example.com", None, "ADV-999", "inactive"),   # null phone + orphan adviser
    (5, "Alex", "Hardy", "lee.brooks@example.com", "+44 20 7946 0055", None, "active"),  # dup name + null adviser_ref
]

_ADVISERS = [
    ("ADV-001", "Dana Fields", "LON"),
    ("ADV-002", "Rui Costa", "MAN"),
    ("ADV-003", "Nia Bell", "BRI"),
]


@pytest.fixture
def crm_connection() -> sqlite3.Connection:
    """In-memory SQLite database mimicking a CRM source system."""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE contact (
            contact_id  INTEGER NOT NULL,
            first_name  TEXT    NOT NULL,
            last_name   TEXT    NOT NULL,
            email       TEXT,
            phone       TEXT,
            adviser_ref TEXT,
            status      TEXT    NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE adviser (
            adviser_ref  TEXT NOT NULL,
            adviser_name TEXT NOT NULL,
            region_code  TEXT NOT NULL
        )
        """
    )
    conn.executemany("INSERT INTO contact VALUES (?, ?, ?, ?, ?, ?, ?)", _CONTACTS)
    conn.executemany("INSERT INTO adviser VALUES (?, ?, ?)", _ADVISERS)
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture
def crm_source(crm_connection: sqlite3.Connection) -> SqliteSourceConnector:
    """Read-only connector over the synthetic CRM."""
    return SqliteSourceConnector(crm_connection, system_name="crm")


@pytest.fixture
def crm_fk_hints() -> list[tuple[str, str, str, str]]:
    """The one foreign-key relationship worth checking in the CRM."""
    return [("contact", "adviser_ref", "adviser", "adviser_ref")]


@pytest.fixture
def owner() -> Owner:
    return Owner(name="Dana Fields", role="Data Owner", email="dana.fields@example.com")


@pytest.fixture
def catalog(owner: Owner) -> RequirementsCatalog:
    """Minimal approved-ish catalog with one source (S-001 = the CRM)."""
    return RequirementsCatalog(
        frontmatter=CatalogFrontmatter(
            template_version="0.2",
            template_type="requirements-catalog",
            engagement=EngagementMeta(
                client="Meridian Asset Management",
                project="Wealth Data Platform",
                start_date=date(2026, 1, 1),
            ),
            phase="sources_quality",
        ),
        sources=[
            Source(
                id="S-001",
                name="Meridian CRM",
                business_owner=owner,
                technical_owner=owner,
                data_owner=owner,
            )
        ],
    )
