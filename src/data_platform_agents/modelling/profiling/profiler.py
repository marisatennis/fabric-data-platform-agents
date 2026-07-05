"""Deterministic source profiling (#56411).

Turns a read-only :class:`~.connectors.SourceConnector` into a
:class:`SourceProfileReport`: per-column null rates, cardinality, candidate
keys, PII signals, and (given foreign-key hints) referential gaps. This is the
"what's in the data" evidence the SourceProfiler agent cites into the catalog's
Source (§3) and Data-quality (§4) sections.

All of it is deterministic and unit-testable against a synthetic source — the
LLM is never in this path. That is deliberate: the profiling numbers are facts
about the data, not something a model should invent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .connectors import SourceConnector

#: Default cap on rows pulled per table. Profiling stays bounded on large
#: sources; a table at exactly this size is flagged ``sampled=True``.
DEFAULT_SAMPLE_LIMIT = 10_000

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^\+?[\d][\d\s().-]{6,}$")

#: Column-name substrings that hint at a PII category. Names are a strong
#: signal; value shape (below) confirms email/phone.
_PII_NAME_HINTS: dict[str, tuple[str, ...]] = {
    "email": ("email", "e_mail"),
    "phone": ("phone", "mobile", "telephone", "msisdn"),
    "name": ("first_name", "last_name", "surname", "forename", "full_name", "fullname"),
    "address": ("address", "postcode", "postal_code", "zipcode", "street"),
    "national_id": ("ssn", "nino", "passport", "national_id"),
    "date_of_birth": ("dob", "date_of_birth", "birth_date"),
}

# Fraction of a string sample that must match a pattern to assert the category.
_VALUE_MATCH_THRESHOLD = 0.6
_VALUE_SAMPLE_SIZE = 200


@dataclass
class ColumnProfile:
    """Profiling stats for one column, computed over the fetched rows."""

    name: str
    data_type: str
    declared_nullable: bool
    total: int
    null_count: int
    distinct_count: int
    pii_categories: list[str] = field(default_factory=list)

    @property
    def null_rate(self) -> float:
        return (self.null_count / self.total) if self.total else 0.0

    @property
    def non_null(self) -> int:
        return self.total - self.null_count

    @property
    def cardinality(self) -> float:
        """Distinct non-null values / non-null values (1.0 == fully unique)."""
        return (self.distinct_count / self.non_null) if self.non_null else 0.0

    @property
    def is_candidate_key(self) -> bool:
        """No nulls and every value distinct across a non-empty column."""
        return (
            self.total > 0
            and self.null_count == 0
            and self.distinct_count == self.total
        )


@dataclass
class TableProfile:
    """Profiling stats for one table."""

    table: str
    row_count: int
    sampled: bool
    columns: list[ColumnProfile]

    def column(self, name: str) -> ColumnProfile | None:
        return next((c for c in self.columns if c.name == name), None)

    def candidate_keys(self) -> list[str]:
        return [c.name for c in self.columns if c.is_candidate_key]


@dataclass
class ReferentialGap:
    """Orphan rate for a from→to key relationship."""

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    orphan_count: int
    checked: int

    @property
    def orphan_rate(self) -> float:
        return (self.orphan_count / self.checked) if self.checked else 0.0


@dataclass
class SourceProfileReport:
    """Everything profiling learned about one source system."""

    system_name: str
    tables: list[TableProfile]
    referential_gaps: list[ReferentialGap] = field(default_factory=list)

    def table(self, name: str) -> TableProfile | None:
        return next((t for t in self.tables if t.table == name), None)

    @property
    def total_rows(self) -> int:
        return sum(t.row_count for t in self.tables)

    @property
    def pii_categories(self) -> list[str]:
        cats: set[str] = set()
        for t in self.tables:
            for c in t.columns:
                cats.update(c.pii_categories)
        return sorted(cats)

    @property
    def contains_pii(self) -> bool:
        return bool(self.pii_categories)


def _detect_pii(column_name: str, values: list[Any]) -> list[str]:
    """Name-hint + value-shape PII detection for one column."""
    cats: set[str] = set()
    lname = column_name.lower()
    for category, hints in _PII_NAME_HINTS.items():
        if any(hint in lname for hint in hints):
            cats.add(category)

    sample = [v for v in values if isinstance(v, str) and v][:_VALUE_SAMPLE_SIZE]
    if sample:
        emails = sum(1 for v in sample if _EMAIL_RE.match(v))
        phones = sum(1 for v in sample if _PHONE_RE.match(v))
        if emails / len(sample) >= _VALUE_MATCH_THRESHOLD:
            cats.add("email")
        elif phones / len(sample) >= _VALUE_MATCH_THRESHOLD:
            cats.add("phone")
    return sorted(cats)


def _check_referential_gaps(
    rows_by_table: dict[str, list[dict[str, Any]]],
    foreign_key_hints: list[tuple[str, str, str, str]],
) -> list[ReferentialGap]:
    gaps: list[ReferentialGap] = []
    for from_table, from_col, to_table, to_col in foreign_key_hints:
        if from_table not in rows_by_table or to_table not in rows_by_table:
            continue
        target_keys = {
            r.get(to_col)
            for r in rows_by_table[to_table]
            if r.get(to_col) is not None
        }
        from_values = [
            r.get(from_col)
            for r in rows_by_table[from_table]
            if r.get(from_col) is not None
        ]
        orphans = sum(1 for v in from_values if v not in target_keys)
        gaps.append(
            ReferentialGap(
                from_table=from_table,
                from_column=from_col,
                to_table=to_table,
                to_column=to_col,
                orphan_count=orphans,
                checked=len(from_values),
            )
        )
    return gaps


def profile_source(
    connector: SourceConnector,
    *,
    sample_limit: int | None = DEFAULT_SAMPLE_LIMIT,
    foreign_key_hints: list[tuple[str, str, str, str]] | None = None,
) -> SourceProfileReport:
    """Profile every table in ``connector`` into a :class:`SourceProfileReport`.

    Args:
        connector: read-only source connector.
        sample_limit: max rows pulled per table (None = full table). A table
            whose fetch hits the limit is flagged ``sampled=True``.
        foreign_key_hints: optional ``(from_table, from_col, to_table, to_col)``
            tuples to check for orphaned references (referential gaps).
    """
    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    tables: list[TableProfile] = []

    for table_name in connector.list_tables():
        schema = connector.get_schema(table_name)
        rows = connector.fetch_rows(table_name, limit=sample_limit)
        rows_by_table[table_name] = rows
        sampled = sample_limit is not None and len(rows) >= sample_limit
        row_count = len(rows)

        col_profiles: list[ColumnProfile] = []
        for col in schema.columns:
            values = [r.get(col.name) for r in rows]
            null_count = sum(1 for v in values if v is None)
            distinct = len({v for v in values if v is not None})
            col_profiles.append(
                ColumnProfile(
                    name=col.name,
                    data_type=col.data_type,
                    declared_nullable=col.nullable,
                    total=row_count,
                    null_count=null_count,
                    distinct_count=distinct,
                    pii_categories=_detect_pii(col.name, values),
                )
            )
        tables.append(
            TableProfile(
                table=table_name,
                row_count=row_count,
                sampled=sampled,
                columns=col_profiles,
            )
        )

    report = SourceProfileReport(system_name=connector.system_name, tables=tables)
    if foreign_key_hints:
        report.referential_gaps = _check_referential_gaps(
            rows_by_table, foreign_key_hints
        )
    return report
