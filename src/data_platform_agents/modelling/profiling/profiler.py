"""Deterministic source profiling (#56411, #58353).

Turns a read-only :class:`~.connectors.SourceConnector` into a
:class:`SourceProfileReport`: per-column null rates, cardinality, candidate
keys, duplicate-key evidence, numeric range, null/violation clustering, PII
signals, and (given foreign-key hints) referential gaps — including gaps that
cross source systems. This is the "what's in the data" evidence the
SourceProfiler agent cites into the catalog's Source (§3) and Data-quality (§4)
sections.

All of it is deterministic and unit-testable against a synthetic source — the
LLM is never in this path. That is deliberate: the profiling numbers are facts
about the data, not something a model should invent.

**Cross-source referential checks (#58353).** A foreign key that points at a
table in *another* source system (POS order lines → the product master's SKU
list) used to be structurally invisible: the profiler only ever saw one
connector's tables. :class:`ForeignKeyHint` can now name the source system on
either side, and ``profile_source(..., related_connectors=...)`` resolves the
target side through the other read-only connectors. The gap records which
system each side came from, so a finding can say *which* system is missing the
key.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Callable

from .connectors import SourceConnector

#: Default cap on rows pulled per table. Profiling stays bounded on large
#: sources; a table at exactly this size is flagged ``sampled=True``.
DEFAULT_SAMPLE_LIMIT = 10_000

#: Distinct orphan keys retained on a :class:`ReferentialGap` so a finding can
#: name the offending values ("ST-0011") rather than only count them.
MAX_ORPHAN_VALUES = 10

#: Distinct duplicated values retained on a :class:`ColumnProfile`.
MAX_DUPLICATE_EXAMPLES = 10

#: A column is only usable as a *grouping* column for clustering if it has at
#: least 2 and at most this many distinct values. Above the cap the "cluster"
#: would be near-unique and therefore meaningless.
MAX_GROUPING_CARDINALITY = 100

#: Clusters kept per column, strongest (highest lift) first.
MAX_CLUSTERS_PER_COLUMN = 3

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


def _is_number(value: Any) -> bool:
    """True for real numerics only — ``bool`` is an ``int`` subclass in Python."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


@dataclass(frozen=True)
class ForeignKeyHint:
    """A declared ``from → to`` key relationship to check for orphans.

    ``from_source`` / ``to_source`` name the *source system* each side lives in.
    Both default to ``None`` meaning "the source being profiled", which keeps
    the historic 4-tuple hint shape working unchanged. Naming them is what makes
    a cross-source check expressible: the same hint list can then be handed to
    every source's profile run and each run picks out the hints it owns.
    """

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    from_source: str | None = None
    to_source: str | None = None

    @classmethod
    def coerce(cls, hint: Any) -> ForeignKeyHint:
        """Accept a :class:`ForeignKeyHint`, a mapping, or a 4-/6-tuple.

        The 4-tuple form is the pre-#58353 signature and stays supported so
        existing callers and tests do not have to change.
        """
        if isinstance(hint, ForeignKeyHint):
            return hint
        if isinstance(hint, Mapping):
            return cls(**hint)
        parts = tuple(hint)
        if len(parts) in (4, 6):
            return cls(*parts)
        raise ValueError(
            "foreign key hint must be a ForeignKeyHint, a mapping, or a 4-/6-tuple "
            "(from_table, from_column, to_table, to_column[, from_source, to_source]); "
            f"got {hint!r}"
        )


@dataclass
class ValueCluster:
    """How a set of "bad" rows concentrates on one value of another column.

    Used to tell a *systematic* gap (one store's overnight snapshot job failed,
    so every row for that store-day is null) apart from background sparseness
    (a merely-optional column). Both look identical as a null *rate*; only the
    distribution separates them.
    """

    #: The grouping column the hits concentrate on (e.g. ``store_id``).
    column: str
    #: The value of that column carrying the most hits (e.g. ``"ST-0004"``).
    value: Any
    #: Rows in the table with that grouping value.
    group_rows: int
    #: Hits (nulls / violations) among those rows.
    group_hits: int
    #: Rows in the table overall.
    total_rows: int
    #: Hits in the table overall.
    total_hits: int

    @property
    def hit_share(self) -> float:
        """Fraction of *all* the column's hits that fall in this group."""
        return (self.group_hits / self.total_hits) if self.total_hits else 0.0

    @property
    def group_share(self) -> float:
        """Fraction of the table's rows that this group accounts for."""
        return (self.group_rows / self.total_rows) if self.total_rows else 0.0

    @property
    def within_group_rate(self) -> float:
        """Hit rate *inside* the group."""
        return (self.group_hits / self.group_rows) if self.group_rows else 0.0

    @property
    def lift(self) -> float:
        """How many times over-represented the hits are in this group.

        ``1.0`` means the hits are spread exactly in proportion to row volume —
        i.e. not clustered at all. Large values mean the problem has a locus.
        """
        return (self.hit_share / self.group_share) if self.group_share else 0.0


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
    #: Distinct values that occur more than once (0 for a unique column).
    duplicate_value_count: int = 0
    #: A sample of those repeated values, for citing in a finding.
    duplicate_examples: list[Any] = field(default_factory=list)
    #: Numeric range over non-null numeric values (``None`` for non-numerics).
    min_value: float | int | None = None
    max_value: float | int | None = None
    #: Count of non-null numeric values below zero.
    negative_count: int = 0
    #: Where the nulls concentrate, strongest first (see :class:`ValueCluster`).
    null_clusters: list[ValueCluster] = field(default_factory=list)
    #: Where the negative values concentrate, strongest first.
    negative_clusters: list[ValueCluster] = field(default_factory=list)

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

    @property
    def duplicate_row_count(self) -> int:
        """Excess rows caused by repeated values (0 when the column is unique).

        For a natural key this is exactly the row fan-out a downstream join
        would suffer: 63 product rows over 60 distinct SKUs == 3 excess rows.
        """
        return max(self.non_null - self.distinct_count, 0)

    @property
    def negative_rate(self) -> float:
        return (self.negative_count / self.non_null) if self.non_null else 0.0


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
    """Orphan rate for a from→to key relationship.

    ``from_source`` / ``to_source`` record which source system each side was
    read from. When they differ the gap is *cross-source* — the shape that was
    structurally undetectable before #58353, and the shape most likely to be a
    real integration defect (one system's entity list is missing rows another
    system is already trading against).
    """

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    orphan_count: int
    checked: int
    from_source: str | None = None
    to_source: str | None = None
    #: Distinct orphaned key values (sample, sorted, capped).
    orphan_values: list[Any] = field(default_factory=list)
    #: Distinct orphaned key values in total (may exceed ``orphan_values``).
    distinct_orphan_keys: int = 0
    #: Distinct non-null key values checked on the ``from`` side.
    distinct_checked_keys: int = 0
    #: True when the *target* table was row-limited — an "orphan" may then just
    #: be a key that was never fetched, so the count is not trustworthy.
    to_sampled: bool = False

    @property
    def orphan_rate(self) -> float:
        return (self.orphan_count / self.checked) if self.checked else 0.0

    @property
    def unmatched_key_rate(self) -> float:
        """Share of the *distinct key space* that has no match.

        Complements :attr:`orphan_rate`: a single missing store is a rounding
        error by row count but an 8% hole in the store dimension.
        """
        return (
            (self.distinct_orphan_keys / self.distinct_checked_keys)
            if self.distinct_checked_keys
            else 0.0
        )

    @property
    def is_cross_source(self) -> bool:
        return (
            self.from_source is not None
            and self.to_source is not None
            and self.from_source != self.to_source
        )


@dataclass
class SourceProfileReport:
    """Everything profiling learned about one source system."""

    system_name: str
    tables: list[TableProfile]
    referential_gaps: list[ReferentialGap] = field(default_factory=list)
    #: ``(table, column)`` pairs in *this* source that some hint declares as the
    #: target of a foreign key — i.e. columns other systems treat as an entity
    #: identity. Duplicates in one of these are a fan-out bug, not a curiosity.
    declared_key_columns: list[tuple[str, str]] = field(default_factory=list)

    def table(self, name: str) -> TableProfile | None:
        return next((t for t in self.tables if t.table == name), None)

    @property
    def total_rows(self) -> int:
        return sum(t.row_count for t in self.tables)

    @property
    def cross_source_gaps(self) -> list[ReferentialGap]:
        return [g for g in self.referential_gaps if g.is_cross_source]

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


def _sorted_sample(values: Iterable[Any], cap: int) -> list[Any]:
    """Deterministic, type-safe sample of distinct values (sorted by ``str``)."""
    return sorted({v for v in values}, key=lambda v: (str(type(v)), str(v)))[:cap]


def _clusters(
    values_by_column: dict[str, list[Any]],
    grouping_columns: Sequence[str],
    target_column: str,
    predicate: Callable[[Any], bool],
    total_rows: int,
) -> list[ValueCluster]:
    """Find where the rows matching ``predicate`` on ``target_column`` concentrate.

    For each candidate grouping column, take the single value carrying the most
    hits and describe it as a :class:`ValueCluster`. Returns the strongest
    clusters (by lift) first. Deciding whether a cluster is *significant* is the
    caller's job (see :mod:`..findings`) — this only reports the distribution.
    """
    target_values = values_by_column[target_column]
    hit_rows = [i for i, v in enumerate(target_values) if predicate(v)]
    if not hit_rows:
        return []

    found: list[ValueCluster] = []
    for group_column in grouping_columns:
        if group_column == target_column:
            continue
        group_values = values_by_column[group_column]
        hit_counts = Counter(
            group_values[i] for i in hit_rows if group_values[i] is not None
        )
        if not hit_counts:
            continue
        value, group_hits = hit_counts.most_common(1)[0]
        group_rows = sum(1 for v in group_values if v == value)
        found.append(
            ValueCluster(
                column=group_column,
                value=value,
                group_rows=group_rows,
                group_hits=group_hits,
                total_rows=total_rows,
                total_hits=len(hit_rows),
            )
        )
    found.sort(key=lambda c: (-c.lift, -c.hit_share, c.column))
    return found[:MAX_CLUSTERS_PER_COLUMN]


class _RowResolver:
    """Resolves ``(source, table) -> rows`` across the primary + related sources.

    Rows already fetched for the source under profile are reused; tables in a
    related source are fetched lazily and cached, so a hint set that never
    crosses sources costs nothing extra.
    """

    def __init__(
        self,
        primary_name: str,
        primary_rows: dict[str, list[dict[str, Any]]],
        related: dict[str, SourceConnector],
        sample_limit: int | None,
    ) -> None:
        self._primary_name = primary_name
        self._primary_rows = primary_rows
        self._related = related
        self._sample_limit = sample_limit
        self._cache: dict[tuple[str, str], tuple[list[dict[str, Any]], bool]] = {}

    def has_table(self, source: str | None, table: str) -> bool:
        if source in (None, self._primary_name):
            if table in self._primary_rows:
                return True
            if source is not None:
                return False
        if source is not None:
            connector = self._related.get(source)
            return connector is not None and table in connector.list_tables()
        return any(table in c.list_tables() for c in self._related.values())

    def resolve(
        self, source: str | None, table: str
    ) -> tuple[str, list[dict[str, Any]], bool] | None:
        """Return ``(source_name, rows, sampled)`` or ``None`` if unresolvable.

        An unqualified table resolves against the source under profile first,
        then the related sources in order — so an unambiguous name needs no
        qualification, and an ambiguous one can be disambiguated explicitly.
        """
        if source in (None, self._primary_name) and table in self._primary_rows:
            rows = self._primary_rows[table]
            sampled = self._sample_limit is not None and len(rows) >= self._sample_limit
            return self._primary_name, rows, sampled
        if source is not None:
            connector = self._related.get(source)
            if connector is None:
                return None
            return self._fetch(connector, table)
        for connector in self._related.values():
            if table in connector.list_tables():
                return self._fetch(connector, table)
        return None

    def _fetch(
        self, connector: SourceConnector, table: str
    ) -> tuple[str, list[dict[str, Any]], bool] | None:
        key = (connector.system_name, table)
        if key not in self._cache:
            if table not in connector.list_tables():
                return None
            rows = connector.fetch_rows(table, limit=self._sample_limit)
            sampled = self._sample_limit is not None and len(rows) >= self._sample_limit
            self._cache[key] = (rows, sampled)
        rows, sampled = self._cache[key]
        return connector.system_name, rows, sampled


def _index_related(
    related: Mapping[str, SourceConnector] | Iterable[SourceConnector] | None,
    primary_name: str,
) -> dict[str, SourceConnector]:
    """Normalise ``related_connectors`` to ``{system_name: connector}``.

    The source under profile is dropped if it is passed again, so a caller can
    hand the same "all connectors" collection to every profile run.
    """
    if not related:
        return {}
    if isinstance(related, Mapping):
        pairs = list(related.items())
    else:
        pairs = [(c.system_name, c) for c in related]
    return {name: conn for name, conn in pairs if name != primary_name}


def _check_referential_gaps(
    hints: Sequence[ForeignKeyHint],
    resolver: _RowResolver,
    primary_name: str,
) -> list[ReferentialGap]:
    """Compute orphan counts for every hint whose ``from`` side is this source.

    A hint explicitly bound to a *different* ``from_source`` is skipped — that
    hint belongs to another source's profile run — which is what makes it safe
    to pass one engagement-wide hint set to every source.
    """
    gaps: list[ReferentialGap] = []
    for hint in hints:
        if hint.from_source not in (None, primary_name):
            continue
        from_side = resolver.resolve(hint.from_source, hint.from_table)
        if from_side is None or hint.from_table not in resolver._primary_rows:
            # The from-table must live in the source being profiled; otherwise
            # the gap would be attributed to the wrong source's report.
            continue
        from_source_name, from_rows, _ = from_side
        to_side = resolver.resolve(hint.to_source, hint.to_table)
        if to_side is None:
            continue
        to_source_name, to_rows, to_sampled = to_side

        target_keys = {
            r.get(hint.to_column)
            for r in to_rows
            if r.get(hint.to_column) is not None
        }
        from_values = [
            r.get(hint.from_column)
            for r in from_rows
            if r.get(hint.from_column) is not None
        ]
        orphan_values = [v for v in from_values if v not in target_keys]
        distinct_orphans = set(orphan_values)
        gaps.append(
            ReferentialGap(
                from_table=hint.from_table,
                from_column=hint.from_column,
                to_table=hint.to_table,
                to_column=hint.to_column,
                orphan_count=len(orphan_values),
                checked=len(from_values),
                from_source=from_source_name,
                to_source=to_source_name,
                orphan_values=_sorted_sample(distinct_orphans, MAX_ORPHAN_VALUES),
                distinct_orphan_keys=len(distinct_orphans),
                distinct_checked_keys=len(set(from_values)),
                to_sampled=to_sampled,
            )
        )
    return gaps


def _declared_key_columns(
    hints: Sequence[ForeignKeyHint],
    resolver: _RowResolver,
    primary_name: str,
) -> list[tuple[str, str]]:
    """``(table, column)`` pairs in this source that a hint points *at*.

    Computed independently of whether the hint's ``from`` side is in this
    source: when profiling the product master we still want to know that some
    other system joins to ``products.sku``, because that is what makes a
    duplicate SKU a fan-out defect rather than a harmless repeat.
    """
    declared: list[tuple[str, str]] = []
    for hint in hints:
        if hint.to_source not in (None, primary_name):
            continue
        if hint.to_table not in resolver._primary_rows:
            continue
        pair = (hint.to_table, hint.to_column)
        if pair not in declared:
            declared.append(pair)
    return declared


def profile_source(
    connector: SourceConnector,
    *,
    sample_limit: int | None = DEFAULT_SAMPLE_LIMIT,
    foreign_key_hints: Sequence[Any] | None = None,
    related_connectors: Mapping[str, SourceConnector]
    | Iterable[SourceConnector]
    | None = None,
) -> SourceProfileReport:
    """Profile every table in ``connector`` into a :class:`SourceProfileReport`.

    Args:
        connector: read-only source connector.
        sample_limit: max rows pulled per table (None = full table). A table
            whose fetch hits the limit is flagged ``sampled=True``.
        foreign_key_hints: optional key relationships to check for orphaned
            references. Each entry may be a :class:`ForeignKeyHint`, a mapping,
            a ``(from_table, from_col, to_table, to_col)`` tuple, or a 6-tuple
            adding ``(from_source, to_source)``.
        related_connectors: other source systems' read-only connectors, so a
            hint whose target table lives in another system can still be
            checked. Passing the source under profile here again is harmless —
            it is filtered out — which lets a caller hand the same collection
            to every run.
    """
    hints = [ForeignKeyHint.coerce(h) for h in (foreign_key_hints or [])]
    related = _index_related(related_connectors, connector.system_name)

    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    tables: list[TableProfile] = []

    for table_name in connector.list_tables():
        schema = connector.get_schema(table_name)
        rows = connector.fetch_rows(table_name, limit=sample_limit)
        rows_by_table[table_name] = rows
        sampled = sample_limit is not None and len(rows) >= sample_limit
        row_count = len(rows)

        values_by_column: dict[str, list[Any]] = {
            col.name: [r.get(col.name) for r in rows] for col in schema.columns
        }

        col_profiles: list[ColumnProfile] = []
        for col in schema.columns:
            values = values_by_column[col.name]
            non_null = [v for v in values if v is not None]
            null_count = len(values) - len(non_null)
            counts = Counter(non_null)
            repeated = [v for v, n in counts.items() if n > 1]
            numbers = [v for v in non_null if _is_number(v)]
            col_profiles.append(
                ColumnProfile(
                    name=col.name,
                    data_type=col.data_type,
                    declared_nullable=col.nullable,
                    total=row_count,
                    null_count=null_count,
                    distinct_count=len(counts),
                    pii_categories=_detect_pii(col.name, values),
                    duplicate_value_count=len(repeated),
                    duplicate_examples=_sorted_sample(repeated, MAX_DUPLICATE_EXAMPLES),
                    min_value=min(numbers) if numbers else None,
                    max_value=max(numbers) if numbers else None,
                    negative_count=sum(1 for v in numbers if v < 0),
                )
            )

        # Second pass: a column can only be a grouping column once its own
        # cardinality is known, so clustering waits for the profiles above.
        grouping_columns = [
            c.name
            for c in col_profiles
            if c.null_count == 0 and 2 <= c.distinct_count <= MAX_GROUPING_CARDINALITY
        ]
        for profile in col_profiles:
            if profile.null_count:
                profile.null_clusters = _clusters(
                    values_by_column,
                    grouping_columns,
                    profile.name,
                    lambda v: v is None,
                    row_count,
                )
            if profile.negative_count:
                profile.negative_clusters = _clusters(
                    values_by_column,
                    grouping_columns,
                    profile.name,
                    lambda v: _is_number(v) and v < 0,
                    row_count,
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
    if hints:
        resolver = _RowResolver(
            connector.system_name, rows_by_table, related, sample_limit
        )
        report.referential_gaps = _check_referential_gaps(
            hints, resolver, connector.system_name
        )
        report.declared_key_columns = _declared_key_columns(
            hints, resolver, connector.system_name
        )
    return report
