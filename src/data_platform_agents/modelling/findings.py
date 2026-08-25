"""Turn a profile report into catalog updates (#56411, #58353, #58354).

Deterministic mappings from a :class:`SourceProfileReport` onto the requirements
catalog:

* :func:`enrich_source` — folds observed volume + PII signals back into the
  catalog's Source item (§3).
* :func:`derive_quality_findings` — mints DataQualityFinding items (§4) from the
  hard signals profiling can prove. Each finding embeds the quantified evidence
  in its ``issue`` text, so "what's in the data" is grounded in the real schema.

Detection classes (#58354 added the last three to the original two):

1. **Orphaned foreign keys**, now including *cross-source* orphans (#58353) — a
   key that points at an entity list held in another source system.
2. **High null rate** — a column mostly empty.
3. **Duplicate natural keys** — a column other systems join to that is not
   actually unique, so every silver/gold join through it fans out.
4. **Domain / range violations** — numeric values outside their allowed domain
   (negative stock), told apart from a legitimate business convention
   (negative sale quantities = returns) by whether the violations *cluster* on
   one source value rather than being distributed.
5. **Clustered low-rate nulls** — a null rate too low to trip (2) but where the
   nulls are concentrated on one entity/day, the signature of a systematic gap
   (a failed overnight snapshot) rather than an optional column.

Kept deterministic on purpose (see the profiler module note). Severity is a
function of the observed evidence, not a model's judgement.
"""

from __future__ import annotations

from collections.abc import Callable

from ..discovery.schemas import DataQualityFinding, Source
from ..discovery.schemas.common import Severity
from .profiling.profiler import SourceProfileReport, ValueCluster

#: Columns at or above this null rate raise a data-quality finding. High by
#: default so a merely-optional column doesn't spam §4.
DEFAULT_NULL_RATE_THRESHOLD = 0.5

#: A distribution counts as *clustered* when one grouping value carries at least
#: this share of all the hits (nulls / violations) AND is over-represented by at
#: least :data:`MIN_CLUSTER_LIFT`. The pair is what separates a systematic
#: source-process defect (one store's job failed) from a distributed business
#: convention (returns booked as negative quantities across the estate).
MIN_CLUSTER_HIT_SHARE = 0.7
MIN_CLUSTER_LIFT = 2.0

#: Below this many violations/nulls, even a perfectly clustered signal is too
#: small to be worth a finding — avoids firing on one-off noise.
MIN_CLUSTERED_HITS = 5

#: Emit callback shape: (issue, severity, remediation) -> None.
_Emit = Callable[[str, Severity, str], None]


def enrich_source(source: Source, report: SourceProfileReport) -> Source:
    """Return a copy of ``source`` with observed volume + PII folded in.

    Only widens what discovery recorded — never clears a field the client
    already confirmed. Profiling can add ``contains_pii``/``pii_categories`` and
    the largest observed row count; it doesn't overwrite a stated volume with a
    sampled one.
    """
    largest = max((t.row_count for t in report.tables), default=0)
    volume = source.volume.model_copy(
        update={
            "largest_table_rows": (
                largest
                if source.volume.largest_table_rows is None
                else max(largest, source.volume.largest_table_rows)
            )
        }
    )
    contains_pii = source.contains_pii or report.contains_pii or None
    pii_categories = sorted(set(source.pii_categories) | set(report.pii_categories))
    return source.model_copy(
        update={
            "volume": volume,
            "contains_pii": contains_pii,
            "pii_categories": pii_categories,
        }
    )


def _next_dq_number(existing: list[DataQualityFinding]) -> int:
    highest = 0
    for finding in existing:
        try:
            highest = max(highest, int(finding.id.split("-", 1)[1]))
        except (IndexError, ValueError):
            continue
    return highest + 1


def _orphan_severity(rate: float, cross_source: bool) -> Severity:
    """Orphan-FK severity from row-orphan rate.

    A cross-source orphan is escalated one notch: a key that has no home in
    *another* system is an integration completeness gap that silently drops (or
    sentinels) rows in the conformed model even when the row-count rate looks
    small — a single missing store breaks a whole dimension.
    """
    if rate >= 0.5:
        return "critical"
    if rate >= 0.1:
        return "critical" if cross_source else "high"
    return "high" if cross_source else "medium"


def _null_severity(rate: float) -> Severity:
    if rate >= 0.9:
        return "high"
    return "medium"


def _is_numeric(value: object) -> bool:
    """True for real numerics only — ``bool`` is an ``int`` subclass in Python."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _significant_cluster(
    clusters: list[ValueCluster], *, categorical_locus_only: bool = False
) -> ValueCluster | None:
    """Return the dominant significant cluster, else ``None``.

    ``clusters`` is pre-sorted strongest-first by the profiler. "Significant"
    means one grouping value both concentrates the hits (:data:`MIN_CLUSTER_HIT_SHARE`)
    and is over-represented relative to its row volume (:data:`MIN_CLUSTER_LIFT`).
    Requiring *both* is deliberate: hit-share alone fires on a tiny table where
    one value trivially holds every hit; lift alone fires on a diffuse signal
    whose top value is over-represented yet holds only a sliver of the hits.

    ``categorical_locus_only`` additionally requires the explanatory value to be
    non-numeric — an *entity* (a store, a supplier), not another signed measure.
    This is what separates a genuine domain violation (negative stock, every bad
    row belonging to one store) from a paired-sign business convention (a POS
    return reverses quantity *and* line total together, so negative line totals
    "cluster" on ``quantity = -1``). The latter is not a defect and flagging it
    would be a false positive worse than a miss.
    """
    for cluster in clusters:
        if cluster.hit_share < MIN_CLUSTER_HIT_SHARE or cluster.lift < MIN_CLUSTER_LIFT:
            continue
        if categorical_locus_only and _is_numeric(cluster.value):
            continue
        return cluster
    return None


def derive_quality_findings(
    report: SourceProfileReport,
    source: Source,
    *,
    existing_findings: list[DataQualityFinding] | None = None,
    null_rate_threshold: float = DEFAULT_NULL_RATE_THRESHOLD,
) -> list[DataQualityFinding]:
    """Mint DataQualityFinding items from the report's hard signals.

    IDs continue the catalog's DQ sequence (``existing_findings``), so appending
    the result keeps IDs unique. The source's ``data_owner`` is set as the
    finding owner — they're accountable for the data's accuracy.
    """
    existing = existing_findings or []
    next_num = _next_dq_number(existing)
    findings: list[DataQualityFinding] = []

    def _emit(issue: str, severity: Severity, remediation: str) -> None:
        nonlocal next_num
        findings.append(
            DataQualityFinding(
                id=f"DQ-{next_num:03d}",
                source_id=source.id,
                issue=issue,
                severity=severity,
                owner=source.data_owner,
                remediation=remediation,
                status="open",
            )
        )
        next_num += 1

    _emit_orphan_findings(report, source, _emit)
    _emit_duplicate_key_findings(report, source, _emit)
    _emit_domain_violation_findings(report, source, _emit)
    _emit_null_findings(report, source, null_rate_threshold, _emit)
    _emit_clustered_null_findings(report, source, null_rate_threshold, _emit)

    return findings


# --- individual detectors --------------------------------------------------
# Each is a pure function of the report; splitting them keeps every detection
# class independently testable and keeps derive_quality_findings a manifest of
# what the profiler proves.


def _emit_orphan_findings(
    report: SourceProfileReport, source: Source, emit: _Emit
) -> None:
    """1. Orphaned foreign keys — within a source *or* across source systems.

    The cross-source case (#58353) is the DQ-003/DQ-004 shape: order lines that
    sell SKUs the product master has purged; a store trading in POS that the
    property store list never listed. Both were structurally invisible when
    referential checks could only see one connector's tables.
    """
    for gap in report.referential_gaps:
        if gap.orphan_count == 0:
            continue
        cross = gap.is_cross_source
        where = f" (source {gap.from_source} → {gap.to_source})" if cross else ""
        examples = ""
        if gap.orphan_values:
            shown = ", ".join(str(v) for v in gap.orphan_values)
            more = (
                f", +{gap.distinct_orphan_keys - len(gap.orphan_values)} more"
                if gap.distinct_orphan_keys > len(gap.orphan_values)
                else ""
            )
            examples = f" e.g. {{{shown}{more}}}"
        emit(
            (
                f"{gap.orphan_rate:.0%} of {source.name} {gap.from_table}."
                f"{gap.from_column} values ({gap.orphan_count}/{gap.checked}, "
                f"{gap.distinct_orphan_keys} distinct key(s){examples}) have no "
                f"matching {gap.to_table}.{gap.to_column} — "
                f"{'cross-source ' if cross else ''}orphaned foreign key"
                f"{where} (observed by profiling)."
            ),
            _orphan_severity(gap.orphan_rate, cross),
            (
                f"Reconcile {gap.from_table}.{gap.from_column} against "
                f"{gap.to_table}.{gap.to_column}"
                + (
                    f"; the {gap.to_source} entity list is missing key(s) the "
                    f"{gap.from_source} system already trades against — add the "
                    f"missing rows upstream or "
                    if cross
                    else "; "
                )
                + "add a sentinel default for unmatched keys before silver conform."
            ),
        )


def _emit_duplicate_key_findings(
    report: SourceProfileReport, source: Source, emit: _Emit
) -> None:
    """3. Duplicate natural keys (#58354, DQ-002).

    Only columns that some system actually *joins to* (a declared FK target —
    the profiler records these in ``declared_key_columns``) are checked. A
    repeated value in such a column is not a curiosity: it fans out every join
    through the key. A merely-repeated attribute column is left alone — that is
    not a defect.
    """
    for table_name, column_name in report.declared_key_columns:
        table = report.table(table_name)
        if table is None:
            continue
        col = table.column(column_name)
        if col is None or col.duplicate_row_count == 0:
            continue
        examples = ", ".join(str(v) for v in col.duplicate_examples)
        emit(
            (
                f"{source.name} {table_name}.{column_name} is a natural key other "
                f"systems join to, but {col.duplicate_value_count} value(s) repeat "
                f"({col.duplicate_row_count} excess row(s) over "
                f"{col.distinct_count} distinct key(s)) — duplicate natural key "
                f"e.g. {{{examples}}} (observed by profiling)."
            ),
            "high",
            (
                f"Deduplicate {table_name} on {column_name} before it feeds a "
                f"silver entity — e.g. keep the latest record per key — so joins "
                f"through the key do not fan out downstream facts."
            ),
        )


def _emit_domain_violation_findings(
    report: SourceProfileReport, source: Source, emit: _Emit
) -> None:
    """4. Domain / range violations (#58354, DQ-005a).

    Fires on a numeric column carrying negative values *only when* the negatives
    concentrate on a single source value (a systematic process defect — Glasgow
    posting shrinkage as raw negatives, no zero-floor). A column where negatives
    are distributed across the estate is left alone: that is the legitimate
    POS-returns convention (negative sale quantities that must flow into net
    revenue), and flagging it would be a false positive worse than a miss.
    """
    for table in report.tables:
        for col in table.columns:
            if col.negative_count < MIN_CLUSTERED_HITS:
                continue
            cluster = _significant_cluster(
                col.negative_clusters, categorical_locus_only=True
            )
            if cluster is None:
                continue
            emit(
                (
                    f"{source.name} {table.table}.{col.name} has {col.negative_count} "
                    f"negative value(s) (min {col.min_value}), "
                    f"{cluster.group_hits} of them ({cluster.hit_share:.0%}) "
                    f"concentrated in {cluster.column}={cluster.value} "
                    f"({cluster.lift:.0f}× over-represented) — domain/range "
                    f"violation, a systematic source defect rather than a "
                    f"distributed business convention (observed by profiling)."
                ),
                "high",
                (
                    f"Confirm the allowed domain for {table.table}.{col.name}; if it "
                    f"cannot be negative, apply a zero-floor or reject at ingest and "
                    f"investigate {cluster.column}={cluster.value} at source."
                ),
            )


def _emit_null_findings(
    report: SourceProfileReport, source: Source, threshold: float, emit: _Emit
) -> None:
    """2. High null rate — a column mostly empty is a conform-time risk."""
    for table in report.tables:
        for col in table.columns:
            if col.total == 0 or col.null_rate < threshold:
                continue
            emit(
                (
                    f"{col.null_rate:.0%} of {source.name} {table.table}.{col.name} "
                    f"rows are null ({col.null_count}/{col.total}) — observed by "
                    f"profiling."
                ),
                _null_severity(col.null_rate),
                (
                    f"Confirm whether {table.table}.{col.name} is optional; if it "
                    f"feeds a required target field, backfill or set a default "
                    f"before silver conform."
                ),
            )


def _emit_clustered_null_findings(
    report: SourceProfileReport, source: Source, threshold: float, emit: _Emit
) -> None:
    """5. Clustered low-rate nulls (#58354, DQ-005b).

    A null rate below the high-null threshold, so (2) never sees it — but the
    nulls all fall on one entity/day. That is a systematic completeness gap (an
    overnight snapshot job that failed for one store), not an optional column,
    and a days-of-cover metric must be told to tolerate the missing day. Only
    fires *below* the threshold so it never double-reports a column (2) covers.
    """
    for table in report.tables:
        for col in table.columns:
            if col.null_count == 0 or col.null_rate >= threshold:
                continue
            if col.null_count < MIN_CLUSTERED_HITS:
                continue
            cluster = _significant_cluster(col.null_clusters)
            if cluster is None:
                continue
            emit(
                (
                    f"{col.null_rate:.1%} of {source.name} {table.table}.{col.name} "
                    f"rows are null ({col.null_count}/{col.total}) — a low rate, but "
                    f"{cluster.group_hits} of the nulls ({cluster.hit_share:.0%}) "
                    f"fall on {cluster.column}={cluster.value} "
                    f"({cluster.lift:.0f}× over-represented): a systematic "
                    f"completeness gap, not an optional column (observed by "
                    f"profiling)."
                ),
                "medium",
                (
                    f"Investigate why {cluster.column}={cluster.value} is missing "
                    f"{col.name}; make downstream metrics over {table.table} "
                    f"tolerate a missing {cluster.column} snapshot rather than "
                    f"treating the gap as a zero."
                ),
            )
