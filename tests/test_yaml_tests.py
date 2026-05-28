"""Tests for the YAML -> TestSpec compiler + runner.

Covers:
  - dim YAML compilation (natural-key grain check)
  - fact YAML compilation (FK orphan checks + composite-grain check)
  - vacuous-pass detection (#55916): 0 violations on 0 sampled rows is NOT a pass
  - markdown rendering of pass / fail / vacuous / error
"""

from __future__ import annotations

import textwrap

import pytest

from data_platform_agents.tools.yaml_tests import (
    TestCheck,
    _extract_fks,
    _extract_grain,
    compile_checks,
    format_markdown,
    run_checks,
)


# ---------------------------------------------------------------------------
# Fixtures: realistic dim + fact YAMLs (shaped after BM's actual conventions)
# ---------------------------------------------------------------------------

DIM_YAML = textwrap.dedent(
    """
    name: d_account
    layer: gold
    target_schema: dimension

    stages:
      - name: build_account
        mode: transformation
        columns:
          - name: AccountID
            data_type: string
            nullable: false
            natural: true
            inputs:
              - expression: "hash(src.account_id)"
          - name: AccountName
            data_type: string
            nullable: false
            inputs:
              - source: src
                column: name
          - name: Segment
            data_type: string
            nullable: true
            extensions:
              in_set: [Key, Strategic, Core]
            inputs:
              - source: src
                column: segmentation
    """
)


FACT_YAML = textwrap.dedent(
    """
    name: f_sales_interaction
    layer: gold
    target_schema: fact

    sources:
      - name: src
        catalog: gold
        schema: silver_salesforce
        table: interaction

    stages:
      - name: build_fact
        mode: transformation
        joins:
          - name: join_ifa
            type: left
            source: d_ifa
            conditions:
              - left: account_id
                right: d_ifa.AccountID
                operator: "="
          - name: join_date
            type: left
            source: d_date
            conditions:
              - left: start_date
                right: d_date.DateNaturalID
                operator: "="

        columns:
          - name: SalesInteractionNaturalID
            data_type: string
            nullable: false
            natural: true
            inputs:
              - column: interaction_id
          - name: FK_IFAID
            data_type: string
            nullable: false
            inputs:
              - expression: "COALESCE(d_ifa.IFAID, 'NO_IFA')"
          - name: FK_DateID
            data_type: string
            nullable: false
            inputs:
              - expression: "COALESCE(d_date.DateID, 'NO_DATE')"

      - name: check_dups
        extensions:
          stage_plugin: check_duplicates
          natural_keys:
            - SalesInteractionNaturalID
            - FK_DateID
          on_duplicate: reject
    """
)


# ---------------------------------------------------------------------------
# Extraction unit tests
# ---------------------------------------------------------------------------

class TestExtractGrain:
    def test_dim_natural_key_becomes_grain(self):
        assert _extract_grain({"stages": [{"columns": [
            {"name": "AccountID", "natural": True},
            {"name": "AccountName"},
        ]}]}) == ["AccountID"]

    def test_fact_composite_grain_from_check_duplicates_plugin(self):
        import yaml as y
        doc = y.safe_load(FACT_YAML)
        grain = _extract_grain(doc)
        assert grain == ["SalesInteractionNaturalID", "FK_DateID"]

    def test_check_duplicates_plugin_wins_over_natural_flag(self):
        # Both signals present; the composite-grain plugin wins.
        doc = {
            "stages": [
                {"columns": [{"name": "X", "natural": True}]},
                {"extensions": {
                    "stage_plugin": "check_duplicates",
                    "natural_keys": ["A", "B"],
                }},
            ]
        }
        assert _extract_grain(doc) == ["A", "B"]

    def test_no_grain_returns_empty(self):
        assert _extract_grain({"stages": []}) == []


class TestExtractFks:
    def test_fact_yaml_yields_one_fk_per_fk_column(self):
        import yaml as y
        doc = y.safe_load(FACT_YAML)
        fks = _extract_fks(doc)
        assert len(fks) == 2
        by_col = {f["fk_col"]: f for f in fks}
        assert by_col["FK_IFAID"] == {
            "fk_col": "FK_IFAID",
            "dim_schema": "dimension",
            "dim_table": "d_ifa",
            "dim_pk": "IFAID",
            "sentinel": "NO_IFA",
        }
        assert by_col["FK_DateID"]["dim_pk"] == "DateID"
        assert by_col["FK_DateID"]["sentinel"] == "NO_DATE"

    def test_dim_yaml_yields_no_fks(self):
        import yaml as y
        doc = y.safe_load(DIM_YAML)
        assert _extract_fks(doc) == []

    def test_f_prefix_dim_alias_routes_to_fact_schema(self):
        # Edge: an FK that references another fact (rare but possible).
        doc = {
            "stages": [{
                "columns": [{
                    "name": "FK_OrderID",
                    "inputs": [{"expression": "COALESCE(f_order.OrderID, 'NO_ORDER')"}],
                }],
            }]
        }
        fks = _extract_fks(doc)
        assert len(fks) == 1
        assert fks[0]["dim_schema"] == "fact"
        assert fks[0]["dim_table"] == "f_order"


# ---------------------------------------------------------------------------
# compile_checks — end-to-end on a dim
# ---------------------------------------------------------------------------

class TestCompileDim:
    def setup_method(self):
        self.checks = compile_checks(DIM_YAML, "dimension", "d_account")
        self.by_name = {c.name: c for c in self.checks}

    def test_row_count_check_present(self):
        assert "Row count > 0" in self.by_name
        assert self.by_name["Row count > 0"].kind == "nonzero_count"

    def test_grain_check_uses_natural_key(self):
        # Dim grain comes from the natural-flagged column.
        grain_check = next(
            c for c in self.checks if c.name.startswith("grain {AccountID}")
        )
        assert grain_check.kind == "zero_rows"
        assert "GROUP BY AccountID" in grain_check.sql
        # Single round-trip: returns (violations, sampled)
        assert "AS violations" in grain_check.sql
        assert "AS sampled" in grain_check.sql

    def test_not_null_checks_present_for_non_nullable_cols(self):
        # AccountID + AccountName are nullable: false → two checks.
        not_null_checks = [c for c in self.checks if "not null" in c.name]
        names = {c.name for c in not_null_checks}
        assert "AccountID not null" in names
        assert "AccountName not null" in names
        # Segment is nullable, no check.
        assert "Segment not null" not in names

    def test_not_null_check_returns_violations_and_sampled(self):
        c = self.by_name["AccountID not null"]
        assert "SUM(CASE WHEN AccountID IS NULL THEN 1 ELSE 0 END)" in c.sql
        assert "COUNT(*) AS sampled" in c.sql

    def test_domain_check_excludes_nulls(self):
        # Segment is nullable; its domain check must skip NULLs (NULL is allowed).
        dom = next(c for c in self.checks if "Segment domain" in c.name)
        assert "Segment IS NOT NULL" in dom.sql
        assert "Segment NOT IN" in dom.sql

    def test_fact_only_checks_not_emitted_for_dim(self):
        # No FKs and no composite-grain plugin on a dim → only the natural-key
        # grain check is present.
        assert not any("orphans" in c.name for c in self.checks)


# ---------------------------------------------------------------------------
# compile_checks — end-to-end on a fact
# ---------------------------------------------------------------------------

class TestCompileFact:
    def setup_method(self):
        self.checks = compile_checks(FACT_YAML, "fact", "f_sales_interaction")
        self.by_name = {c.name: c for c in self.checks}

    def test_composite_grain_check_uses_both_columns(self):
        grain = next(
            c for c in self.checks
            if c.name.startswith("grain {SalesInteractionNaturalID, FK_DateID}")
        )
        assert grain.kind == "zero_rows"
        assert "GROUP BY SalesInteractionNaturalID, FK_DateID" in grain.sql

    def test_fk_resolves_check_per_fk(self):
        fk_checks = [c for c in self.checks if "orphans" in c.name]
        assert len(fk_checks) == 2
        names = {c.name for c in fk_checks}
        assert any("FK_IFAID → dimension.d_ifa.IFAID" in n for n in names)
        assert any("FK_DateID → dimension.d_date.DateID" in n for n in names)

    def test_fk_check_left_joins_dim_and_excludes_sentinel(self):
        ifa = next(c for c in self.checks if "FK_IFAID" in c.name and "orphans" in c.name)
        sql = ifa.sql
        assert "LEFT JOIN dimension.d_ifa d ON f.FK_IFAID = d.IFAID" in sql
        assert "d.IFAID IS NULL" in sql
        # Sentinel rows are NOT counted as orphans.
        assert "f.FK_IFAID <> 'NO_IFA'" in sql

    def test_fk_check_returns_violations_and_sampled(self):
        ifa = next(c for c in self.checks if "FK_IFAID" in c.name and "orphans" in c.name)
        assert "AS violations" in ifa.sql
        assert "AS sampled" in ifa.sql


# ---------------------------------------------------------------------------
# run_checks — vacuous-pass detection (#55916)
# ---------------------------------------------------------------------------

class FakeExecuteSqlQuery:
    """Stand-in for the execute_sql_query tool. Maps SQL → result row(s)."""

    def __init__(self, responses):
        self._responses = responses
        self.calls: list[str] = []

        class _Proxy:
            def __init__(self, outer):
                self._outer = outer

            async def __call__(self, sql: str):
                self._outer.calls.append(sql)
                if sql in self._outer._responses:
                    return self._outer._responses[sql]
                # match by substring
                for s, v in self._outer._responses.items():
                    if s in sql:
                        return v
                return {"rows": [[0]]}

        # match the production tool's .func attribute
        self.func = _Proxy(self)


@pytest.mark.asyncio
class TestVacuousDetection:
    async def test_zero_violations_on_zero_sampled_is_vacuous_not_pass(self):
        check = TestCheck(
            name="X not null",
            sql="SELECT SUM(CASE WHEN X IS NULL THEN 1 ELSE 0 END) AS violations, COUNT(*) AS sampled FROM t",
            kind="zero_rows",
        )
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[0, 0]]}})
        results, all_passed = await run_checks([check], fake)
        assert all_passed is True  # vacuous is NOT counted as a failure
        r = results[0]
        assert r["violations"] == 0
        assert r["sampled"] == 0
        assert r["vacuous"] is True
        assert r["passed"] is None  # neither pass nor fail

    async def test_zero_violations_on_populated_table_is_pass(self):
        check = TestCheck(
            name="X not null",
            sql="SELECT SUM(...) AS violations, COUNT(*) AS sampled FROM t",
            kind="zero_rows",
        )
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[0, 787]]}})
        results, all_passed = await run_checks([check], fake)
        assert all_passed is True
        assert results[0]["passed"] is True
        assert results[0]["vacuous"] is False
        assert results[0]["sampled"] == 787

    async def test_nonzero_violations_is_fail(self):
        check = TestCheck(
            name="X not null",
            sql="SELECT SUM(...) AS violations, COUNT(*) AS sampled FROM t",
            kind="zero_rows",
        )
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[5, 787]]}})
        results, all_passed = await run_checks([check], fake)
        assert all_passed is False
        assert results[0]["passed"] is False
        assert results[0]["violations"] == 5

    async def test_sql_null_violations_treated_as_zero(self):
        # SQL Server returns NULL for SUM(CASE...) over zero rows; treat as 0.
        check = TestCheck(
            name="X not null",
            sql="SELECT SUM(...) AS violations, COUNT(*) AS sampled FROM t",
            kind="zero_rows",
        )
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[None, 0]]}})
        results, _ = await run_checks([check], fake)
        assert results[0]["violations"] == 0
        assert results[0]["vacuous"] is True

    async def test_row_count_check_pass_and_fail(self):
        check = TestCheck(
            name="Row count > 0",
            sql="SELECT COUNT(*) AS n FROM t",
            kind="nonzero_count",
        )
        fake_ok = FakeExecuteSqlQuery({"FROM t": {"rows": [[787]]}})
        results, ok = await run_checks([check], fake_ok)
        assert ok is True
        assert results[0]["passed"] is True

        fake_empty = FakeExecuteSqlQuery({"FROM t": {"rows": [[0]]}})
        results, ok = await run_checks([check], fake_empty)
        assert ok is False
        assert results[0]["passed"] is False

    async def test_query_error_is_surfaced_and_fails(self):
        check = TestCheck(name="X", sql="SELECT", kind="zero_rows")
        fake = FakeExecuteSqlQuery({"SELECT": {"error": "Invalid object name dbo.t"}})
        results, ok = await run_checks([check], fake)
        assert ok is False
        assert results[0]["error"].startswith("Invalid object name")
        assert results[0]["passed"] is None


# ---------------------------------------------------------------------------
# format_markdown
# ---------------------------------------------------------------------------

class TestFormatMarkdown:
    def test_renders_pass_fail_vacuous_error_in_one_table(self):
        results = [
            {"name": "row_count", "kind": "nonzero_count", "violations": None,
             "sampled": 787, "passed": True, "vacuous": False},
            {"name": "x not null", "kind": "zero_rows", "violations": 0,
             "sampled": 787, "passed": True, "vacuous": False},
            {"name": "y unique", "kind": "zero_rows", "violations": 3,
             "sampled": 787, "passed": False, "vacuous": False},
            {"name": "z domain", "kind": "zero_rows", "violations": 0,
             "sampled": 0, "passed": None, "vacuous": True},
            {"name": "fk orphans", "kind": "zero_rows", "violations": None,
             "sampled": None, "passed": None, "vacuous": False,
             "error": "Invalid object name"},
        ]
        md = format_markdown(results, "fact.f_x")
        assert "## Agent test results — `fact.f_x`" in md
        assert "| Violating rows | Sampled rows | Status |" in md
        assert "✅ pass" in md
        assert "❌ fail" in md
        assert "⚠️ vacuous" in md
        assert "⚠️ error" in md
        # Sampled count is shown
        assert "| 787 |" in md
        # Vacuous row shows 0 sampled
        assert "| 0 | ⚠️ vacuous" in md
