"""Tests for the reconciliation spec parser + assertion runner."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from data_platform_agents.build.tools.reconciliation import (
    AssertionResult,
    ReconciliationReport,
    ReconciliationSpec,
    SumEqualsAssertion,
    run_reconciliation,
)


class FakeLakehouseQuery:
    """Duck-typed stand-in for LakehouseQuery used by run_reconciliation.

    Each method just returns whatever the test arranges. Tracks calls
    so tests can assert against arg shape (e.g. which schema/table got
    queried, what key columns the unique-key check used).
    """

    def __init__(self, **returns):
        self._returns = returns
        self.calls: list[tuple[str, tuple]] = []

    def _record(self, name, *args):
        self.calls.append((name, args))
        if name in self._returns:
            v = self._returns[name]
            return v(*args) if callable(v) else v
        return 0

    def get_row_count(self, schema, table):
        return self._record("get_row_count", schema, table)

    def get_columns(self, schema, table):
        return self._record("get_columns", schema, table) or []

    def get_duplicate_count(self, schema, table, keys):
        return self._record("get_duplicate_count", schema, table, tuple(keys))

    def get_null_count(self, schema, table, column):
        return self._record("get_null_count", schema, table, column)

    def get_column_sum(self, schema, table, column, where=""):
        return self._record("get_column_sum", schema, table, column, where)


# =============================================================================
# Spec parsing
# =============================================================================


class TestReconciliationSpecParsing:
    def test_from_yaml_text(self):
        text = """
        table: d_contact
        schema: gold
        assertions:
          row_count_min: 1000
          row_count_max: 5000000
          expected_columns: [contact_id, contact_name]
          unique_keys: [contact_id]
          not_null_columns: [contact_id, contact_name]
          sum_equals:
            - column: fum
              expected: 12345678.90
              tolerance: 0.01
              where: "month = '2026-03'"
        """
        spec = ReconciliationSpec.from_yaml(text)
        assert spec.table == "d_contact"
        assert spec.schema == "gold"
        assert spec.row_count_min == 1000
        assert spec.row_count_max == 5_000_000
        assert spec.expected_columns == ["contact_id", "contact_name"]
        assert spec.unique_keys == ["contact_id"]
        assert spec.not_null_columns == ["contact_id", "contact_name"]
        assert len(spec.sum_equals) == 1
        assert spec.sum_equals[0].column == "fum"
        assert spec.sum_equals[0].expected == 12345678.90
        assert spec.sum_equals[0].tolerance == 0.01
        assert spec.sum_equals[0].where == "month = '2026-03'"

    def test_from_yaml_path(self, tmp_path: Path):
        f = tmp_path / "spec.yaml"
        f.write_text("table: d_x\nschema: gold\nassertions:\n  row_count_min: 1\n")
        spec = ReconciliationSpec.from_yaml(f)
        assert spec.table == "d_x"
        assert spec.row_count_min == 1

    def test_from_yaml_dict(self):
        spec = ReconciliationSpec.from_yaml(
            {"table": "d_x", "assertions": {"row_count_min": 1}}
        )
        assert spec.schema == "gold"  # default
        assert spec.row_count_min == 1

    def test_minimal_spec_has_sensible_defaults(self):
        spec = ReconciliationSpec.from_yaml({"table": "d_x"})
        assert spec.schema == "gold"
        assert spec.row_count_min is None
        assert spec.row_count_max is None
        assert spec.expected_columns == []
        assert spec.unique_keys == []
        assert spec.not_null_columns == []
        assert spec.sum_equals == []

    def test_non_mapping_top_level_raises(self):
        with pytest.raises(ValueError, match="mapping at the top level"):
            ReconciliationSpec.from_yaml("- not a mapping\n- a list\n")

    def test_sum_equals_tolerance_defaults_to_zero(self):
        spec = ReconciliationSpec.from_yaml(
            {"table": "t", "assertions": {"sum_equals": [{"column": "x", "expected": 1.0}]}}
        )
        assert spec.sum_equals[0].tolerance == 0.0
        assert spec.sum_equals[0].where == ""


# =============================================================================
# Assertion running — PASS paths
# =============================================================================


class TestRunReconciliationPass:
    def test_row_count_bounds_pass(self):
        spec = ReconciliationSpec(table="t", row_count_min=100, row_count_max=1000)
        lh = FakeLakehouseQuery(get_row_count=500)
        report = run_reconciliation(spec, lh)
        assert report.passed
        names = {r.name for r in report.results}
        assert "row_count_min" in names
        assert "row_count_max" in names
        assert all(r.passed for r in report.results)

    def test_expected_columns_present(self):
        spec = ReconciliationSpec(table="t", expected_columns=["a", "b"])
        lh = FakeLakehouseQuery(get_columns=["a", "b", "c"])
        report = run_reconciliation(spec, lh)
        assert report.passed
        r = next(r for r in report.results if r.name == "expected_columns")
        assert r.actual == ["a", "b", "c"]

    def test_unique_keys_no_duplicates(self):
        spec = ReconciliationSpec(table="t", unique_keys=["id"])
        lh = FakeLakehouseQuery(get_duplicate_count=0)
        report = run_reconciliation(spec, lh)
        assert report.passed

    def test_not_null_all_clean(self):
        spec = ReconciliationSpec(table="t", not_null_columns=["a", "b"])
        lh = FakeLakehouseQuery(get_null_count=0)
        report = run_reconciliation(spec, lh)
        # Should run one assertion per column
        names = [r.name for r in report.results]
        assert names == ["not_null[a]", "not_null[b]"]
        assert report.passed

    def test_sum_equals_within_tolerance(self):
        spec = ReconciliationSpec(
            table="t",
            sum_equals=[SumEqualsAssertion(column="x", expected=100.0, tolerance=0.5)],
        )
        lh = FakeLakehouseQuery(get_column_sum=100.3)
        report = run_reconciliation(spec, lh)
        assert report.passed
        r = next(r for r in report.results if "sum" in r.name)
        assert "delta=0.3" in r.detail


# =============================================================================
# Assertion running — FAIL paths
# =============================================================================


class TestRunReconciliationFail:
    def test_row_count_below_min_fails(self):
        spec = ReconciliationSpec(table="t", row_count_min=100)
        lh = FakeLakehouseQuery(get_row_count=50)
        report = run_reconciliation(spec, lh)
        assert not report.passed
        assert report.failed_count == 1
        r = report.results[0]
        assert r.name == "row_count_min"
        assert r.actual == 50

    def test_row_count_above_max_fails(self):
        spec = ReconciliationSpec(table="t", row_count_max=1000)
        lh = FakeLakehouseQuery(get_row_count=5000)
        report = run_reconciliation(spec, lh)
        assert not report.passed
        assert report.results[0].name == "row_count_max"

    def test_missing_expected_columns_fails_and_lists_them(self):
        spec = ReconciliationSpec(table="t", expected_columns=["a", "b", "missing"])
        lh = FakeLakehouseQuery(get_columns=["a", "b"])
        report = run_reconciliation(spec, lh)
        r = next(r for r in report.results if r.name == "expected_columns")
        assert not r.passed
        assert "missing" in r.detail

    def test_duplicate_keys_fail(self):
        spec = ReconciliationSpec(table="t", unique_keys=["id"])
        lh = FakeLakehouseQuery(get_duplicate_count=42)
        report = run_reconciliation(spec, lh)
        r = next(r for r in report.results if r.name.startswith("unique_keys"))
        assert not r.passed
        assert r.actual == 42

    def test_not_null_with_nulls_fails_only_failing_column(self):
        spec = ReconciliationSpec(table="t", not_null_columns=["good", "bad"])
        lh = FakeLakehouseQuery(
            get_null_count=lambda s, t, c: 0 if c == "good" else 7
        )
        report = run_reconciliation(spec, lh)
        good = next(r for r in report.results if r.name == "not_null[good]")
        bad = next(r for r in report.results if r.name == "not_null[bad]")
        assert good.passed
        assert not bad.passed
        assert bad.actual == 7

    def test_sum_equals_outside_tolerance_fails(self):
        spec = ReconciliationSpec(
            table="t",
            sum_equals=[SumEqualsAssertion(column="x", expected=100.0, tolerance=0.5)],
        )
        lh = FakeLakehouseQuery(get_column_sum=110.0)
        report = run_reconciliation(spec, lh)
        assert not report.passed
        r = report.results[0]
        assert "delta=10" in r.detail


# =============================================================================
# Report formatting + source attribution
# =============================================================================


class TestReconciliationReport:
    def test_summary_lists_every_assertion(self):
        spec = ReconciliationSpec(
            table="d_x",
            schema="gold",
            row_count_min=10,
            unique_keys=["id"],
        )
        lh = FakeLakehouseQuery(get_row_count=100, get_duplicate_count=0)
        report = run_reconciliation(spec, lh, spec_source="ticket")
        summary = report.to_summary()
        assert "gold.d_x" in summary
        assert "Spec source: ticket" in summary
        assert "row_count_min" in summary
        assert "unique_keys" in summary
        assert "PASS" in summary

    def test_summary_shows_fail_marker(self):
        spec = ReconciliationSpec(table="t", row_count_min=1000)
        lh = FakeLakehouseQuery(get_row_count=0)
        report = run_reconciliation(spec, lh)
        summary = report.to_summary()
        assert "FAIL" in summary

    def test_spec_source_round_trips(self):
        spec = ReconciliationSpec(table="t", row_count_min=1)
        lh = FakeLakehouseQuery(get_row_count=10)
        report = run_reconciliation(spec, lh, spec_source="control_table")
        assert report.spec_source == "control_table"


# =============================================================================
# Mixed scenarios — both PASS and FAIL within a single run
# =============================================================================


class TestMixedScenarios:
    def test_partial_failure_reported_correctly(self):
        spec = ReconciliationSpec(
            table="t",
            row_count_min=10,
            row_count_max=100,
            expected_columns=["a"],
            unique_keys=["a"],
            not_null_columns=["a"],
        )
        lh = FakeLakehouseQuery(
            get_row_count=50,            # PASS row count
            get_columns=["a", "b"],      # PASS expected_columns
            get_duplicate_count=5,       # FAIL unique_keys
            get_null_count=0,            # PASS not_null
        )
        report = run_reconciliation(spec, lh)
        assert not report.passed
        assert report.failed_count == 1
        assert len(report.results) == 5  # 2 row_count + 1 cols + 1 unique + 1 not_null

    def test_assertions_only_run_when_spec_includes_them(self):
        spec = ReconciliationSpec(table="t")  # nothing configured
        lh = FakeLakehouseQuery(get_row_count=0)
        report = run_reconciliation(spec, lh)
        # No assertions ran -> all() of empty is True -> trivially passes
        assert report.passed
        assert report.results == []
