"""Turn a profile report into catalog updates (#56411).

Two deterministic mappings from a :class:`SourceProfileReport` onto the
requirements catalog:

* :func:`enrich_source` — folds observed volume + PII signals back into the
  catalog's Source item (§3).
* :func:`derive_quality_findings` — mints DataQualityFinding items (§4) from
  the hard signals profiling can prove: orphaned foreign keys and columns whose
  null rate crosses a threshold. Each finding embeds the quantified evidence in
  its ``issue`` text, so "what's in the data" is grounded in the real schema.

Kept deterministic on purpose (see the profiler module note). Severity is a
function of the observed rate, not a model's judgement.
"""

from __future__ import annotations

from ..discovery.schemas import DataQualityFinding, Source
from ..discovery.schemas.common import Severity
from .profiling.profiler import SourceProfileReport

#: Columns at or above this null rate raise a data-quality finding. High by
#: default so a merely-optional column doesn't spam §4.
DEFAULT_NULL_RATE_THRESHOLD = 0.5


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


def _orphan_severity(rate: float) -> Severity:
    if rate >= 0.5:
        return "critical"
    if rate >= 0.1:
        return "high"
    return "medium"


def _null_severity(rate: float) -> Severity:
    if rate >= 0.9:
        return "high"
    return "medium"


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

    # 1. Orphaned foreign keys — the DQ-001 pattern (a fact FK with no match).
    for gap in report.referential_gaps:
        if gap.orphan_count == 0:
            continue
        _emit(
            issue=(
                f"{gap.orphan_rate:.0%} of {source.name} {gap.from_table}."
                f"{gap.from_column} values ({gap.orphan_count}/{gap.checked}) have "
                f"no matching {gap.to_table}.{gap.to_column} — orphaned foreign key "
                f"(observed by profiling)."
            ),
            severity=_orphan_severity(gap.orphan_rate),
            remediation=(
                f"Reconcile {gap.from_table}.{gap.from_column} against "
                f"{gap.to_table}.{gap.to_column}; add a sentinel default for "
                f"unmatched keys or fix the upstream data before silver conform."
            ),
        )

    # 2. High null rate — a column mostly empty is a conform-time risk.
    for table in report.tables:
        for col in table.columns:
            if col.total == 0 or col.null_rate < null_rate_threshold:
                continue
            _emit(
                issue=(
                    f"{col.null_rate:.0%} of {source.name} {table.table}.{col.name} "
                    f"rows are null ({col.null_count}/{col.total}) — observed by "
                    f"profiling."
                ),
                severity=_null_severity(col.null_rate),
                remediation=(
                    f"Confirm whether {table.table}.{col.name} is optional; if it "
                    f"feeds a required target field, backfill or set a default "
                    f"before silver conform."
                ),
            )

    return findings
