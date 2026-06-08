"""Spec-driven reconciliation for the Reconciler agent.

A reconciliation spec declares what "good output" looks like for a table.
The Reconciler agent loads a spec from one of three sources (ticket attachment,
repo file, control table), runs the assertions against the gold lakehouse via
LakehouseQuery, and returns a ReconciliationReport.

Spec format (YAML)
------------------
.. code-block:: yaml

    table: d_contact
    schema: gold
    assertions:
      row_count_min: 1000
      row_count_max: 5_000_000
      expected_columns: [contact_id, contact_name, ifa_id, source_modified]
      unique_keys: [contact_id]
      not_null_columns: [contact_id, contact_name]
      sum_equals:
        - column: fum
          expected: 12_345_678.90
          tolerance: 0.01    # absolute
          where: "month = '2026-03'"
      sample_match:           # not yet implemented in v1
        - column: ifa_id
          must_include: ["IFA001", "IFA002"]

Source resolution order (Reconciler agent):
  1. ADO ticket attachment named ``recon-spec.yaml``
  2. ``design/reconciliation/<table>.yaml`` in the repo
  3. ``control.reconciliation_specs`` row keyed by table name

This module is pure: it parses a spec and runs assertions. Reading the spec
from its source is the agent's job.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
import yaml

logger = structlog.get_logger()


# =============================================================================
# Spec models
# =============================================================================


@dataclass
class SumEqualsAssertion:
    column: str
    expected: float
    tolerance: float = 0.0
    where: str = ""


@dataclass
class ReconciliationSpec:
    """A reconciliation spec for one table."""

    table: str
    schema: str = "gold"
    row_count_min: int | None = None
    row_count_max: int | None = None
    expected_columns: list[str] = field(default_factory=list)
    unique_keys: list[str] = field(default_factory=list)
    not_null_columns: list[str] = field(default_factory=list)
    sum_equals: list[SumEqualsAssertion] = field(default_factory=list)

    @classmethod
    def from_yaml(cls, source: str | Path | dict[str, Any]) -> "ReconciliationSpec":
        """Load a spec from YAML text, a file path, or an already-parsed dict."""
        if isinstance(source, dict):
            data = source
        elif isinstance(source, Path):
            data = yaml.safe_load(source.read_text())
        else:
            data = yaml.safe_load(source)

        if not isinstance(data, dict):
            raise ValueError("Reconciliation spec must be a YAML mapping at the top level")

        assertions = data.get("assertions", {}) or {}
        sum_equals = [
            SumEqualsAssertion(
                column=s["column"],
                expected=float(s["expected"]),
                tolerance=float(s.get("tolerance", 0)),
                where=s.get("where", ""),
            )
            for s in assertions.get("sum_equals", []) or []
        ]
        return cls(
            table=data["table"],
            schema=data.get("schema", "gold"),
            row_count_min=assertions.get("row_count_min"),
            row_count_max=assertions.get("row_count_max"),
            expected_columns=list(assertions.get("expected_columns", []) or []),
            unique_keys=list(assertions.get("unique_keys", []) or []),
            not_null_columns=list(assertions.get("not_null_columns", []) or []),
            sum_equals=sum_equals,
        )


# =============================================================================
# Report models
# =============================================================================


@dataclass
class AssertionResult:
    name: str
    passed: bool
    expected: Any
    actual: Any
    detail: str = ""


@dataclass
class ReconciliationReport:
    """Result of running all assertions in a spec."""

    spec_source: str  # "ticket" | "repo" | "control_table"
    table: str
    schema: str
    results: list[AssertionResult]

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def failed_count(self) -> int:
        return sum(1 for r in self.results if not r.passed)

    def to_summary(self) -> str:
        """One-line-per-assertion summary for ADO comments or logs."""
        lines = [
            f"Reconciliation report for {self.schema}.{self.table}",
            f"Spec source: {self.spec_source}",
            f"Result: {'PASS' if self.passed else 'FAIL'} ({len(self.results) - self.failed_count}/{len(self.results)} passed)",
            "",
        ]
        for r in self.results:
            marker = "PASS" if r.passed else "FAIL"
            line = f"  [{marker}] {r.name}: expected {r.expected!r}, actual {r.actual!r}"
            if r.detail:
                line += f" -- {r.detail}"
            lines.append(line)
        return "\n".join(lines)


# =============================================================================
# Runner
# =============================================================================


def run_reconciliation(
    spec: ReconciliationSpec,
    lakehouse_query,
    spec_source: str = "repo",
) -> ReconciliationReport:
    """Run all assertions in ``spec`` against the lakehouse via ``lakehouse_query``.

    Args:
        spec: parsed reconciliation spec
        lakehouse_query: a LakehouseQuery instance (see tools/lakehouse_query.py).
            Duck-typed: must expose get_row_count, get_columns, get_duplicate_count,
            get_null_count, and get_column_sum.
        spec_source: where the spec came from -- "ticket" | "repo" | "control_table" --
            so the report can attribute correctly.

    Returns:
        A ReconciliationReport whose ``passed`` reflects the overall result.
    """
    log = logger.bind(component="reconciliation", table=f"{spec.schema}.{spec.table}")
    results: list[AssertionResult] = []

    row_count = lakehouse_query.get_row_count(spec.schema, spec.table)

    if spec.row_count_min is not None:
        results.append(
            AssertionResult(
                name="row_count_min",
                passed=row_count >= spec.row_count_min,
                expected=f">= {spec.row_count_min}",
                actual=row_count,
            )
        )

    if spec.row_count_max is not None:
        results.append(
            AssertionResult(
                name="row_count_max",
                passed=row_count <= spec.row_count_max,
                expected=f"<= {spec.row_count_max}",
                actual=row_count,
            )
        )

    if spec.expected_columns:
        actual_cols = lakehouse_query.get_columns(spec.schema, spec.table)
        missing = [c for c in spec.expected_columns if c not in actual_cols]
        results.append(
            AssertionResult(
                name="expected_columns",
                passed=not missing,
                expected=spec.expected_columns,
                actual=actual_cols,
                detail=("missing: " + ", ".join(missing)) if missing else "",
            )
        )

    if spec.unique_keys:
        dup_count = lakehouse_query.get_duplicate_count(spec.schema, spec.table, spec.unique_keys)
        results.append(
            AssertionResult(
                name=f"unique_keys[{','.join(spec.unique_keys)}]",
                passed=dup_count == 0,
                expected=0,
                actual=dup_count,
                detail="0 = no duplicate natural-key groups",
            )
        )

    for col in spec.not_null_columns:
        null_count = lakehouse_query.get_null_count(spec.schema, spec.table, col)
        results.append(
            AssertionResult(
                name=f"not_null[{col}]",
                passed=null_count == 0,
                expected=0,
                actual=null_count,
            )
        )

    for s in spec.sum_equals:
        actual_sum = lakehouse_query.get_column_sum(spec.schema, spec.table, s.column, s.where)
        delta = abs(actual_sum - s.expected)
        passed = delta <= s.tolerance
        results.append(
            AssertionResult(
                name=f"sum[{s.column}]" + (f" where {s.where}" if s.where else ""),
                passed=passed,
                expected=f"{s.expected} +/- {s.tolerance}",
                actual=actual_sum,
                detail=f"delta={delta:.4f}",
            )
        )

    report = ReconciliationReport(
        spec_source=spec_source,
        table=spec.table,
        schema=spec.schema,
        results=results,
    )
    log.info("reconciliation_complete", passed=report.passed, failed=report.failed_count)
    return report
