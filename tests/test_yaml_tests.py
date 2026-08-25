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

from data_platform_agents.build.tools.yaml_tests import (
    TestCheck,
    _extract_fks,
    _extract_grain,
    compile_checks,
    format_markdown,
    resolve_sentinel_rate_threshold,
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

    def test_bare_ref_expr_with_column_default_is_recognised(self):
        # The agent emits this shape, not BM's COALESCE shape. The sentinel
        # lives on the column's `default:` field instead of inside the expr.
        # Real example from f_aum_snapshot (PR #26369).
        doc = {
            "stages": [{
                "columns": [{
                    "name": "FK_AdviserID",
                    "default": "NO_ADVISER",
                    "inputs": [{"expression": "d_adviser.AdviserID"}],
                }],
            }]
        }
        fks = _extract_fks(doc)
        assert len(fks) == 1
        assert fks[0] == {
            "fk_col": "FK_AdviserID",
            "dim_schema": "dimension",
            "dim_table": "d_adviser",
            "dim_pk": "AdviserID",
            "sentinel": "NO_ADVISER",
        }

    def test_bare_ref_without_default_is_not_an_fk(self):
        # No sentinel → we can't construct a meaningful orphan check.
        doc = {
            "stages": [{
                "columns": [{
                    "name": "FK_X",
                    "inputs": [{"expression": "d_x.X"}],
                }],
            }]
        }
        assert _extract_fks(doc) == []

    def test_bare_ref_with_variable_default_is_not_an_fk(self):
        # BM-shaped default ${...} is a runtime placeholder, NOT a real
        # sentinel string. Using it would make every fact row falsely count
        # as an orphan (the literal text never matches a real row).
        doc = {
            "stages": [{
                "columns": [{
                    "name": "FK_X",
                    "default": "${defaults.columns.default_string}",
                    "inputs": [{"expression": "d_x.X"}],
                }],
            }]
        }
        assert _extract_fks(doc) == []


# ---------------------------------------------------------------------------
# Critical fixes — pre-merge issues caught in review
# ---------------------------------------------------------------------------

class TestDefaultPlaceholderNotPolluted:
    """The BM-shape `default: ${defaults.columns.default_string}` must NOT
    leak into the domain check's allowed-values list."""

    def test_variable_default_is_skipped_from_allowed_values(self):
        yaml_text = textwrap.dedent("""
            name: t
            target_schema: dimension
            stages:
              - name: s
                columns:
                  - name: Segment
                    data_type: string
                    nullable: true
                    default: "${defaults.columns.default_string}"
                    extensions:
                      in_set: [Key, Strategic, Core]
                    inputs:
                      - source: src
                        column: seg
        """)
        checks = compile_checks(yaml_text, "dimension", "t")
        dom = next(c for c in checks if c.name.startswith("Segment domain"))
        # The allowed-values label should be EXACTLY the in_set; the
        # placeholder text should NOT appear.
        assert "${defaults" not in dom.name
        assert "${" not in dom.sql
        assert dom.name == "Segment domain ⊆ {Key, Strategic, Core}"

    def test_real_string_default_is_still_added(self):
        # The agent's d_account uses a literal default like 'Unknown' — keep
        # the existing behavior of widening allowed-values by it.
        yaml_text = textwrap.dedent("""
            name: t
            target_schema: dimension
            stages:
              - name: s
                columns:
                  - name: Segment
                    nullable: true
                    default: "Unknown"
                    extensions:
                      in_set: [Key, Strategic, Core]
                    inputs:
                      - source: src
                        column: seg
        """)
        checks = compile_checks(yaml_text, "dimension", "t")
        dom = next(c for c in checks if c.name.startswith("Segment domain"))
        assert "Unknown" in dom.name


class TestAllNullColumnIsVacuous:
    """A column that is 100% NULL on a populated table must surface as
    ⚠ vacuous on its (NULL-skipping) domain check — exactly the case
    #55916 called out from the d_account review."""

    def test_domain_check_on_nullable_uses_non_null_sample(self):
        yaml_text = textwrap.dedent("""
            name: t
            stages:
              - name: s
                columns:
                  - name: Market
                    nullable: true
                    extensions:
                      in_set: [Wholesale, Retail]
                    inputs:
                      - source: src
                        column: market
        """)
        checks = compile_checks(yaml_text, "dimension", "t")
        dom = next(c for c in checks if c.name.startswith("Market domain"))
        # Sampled is non-NULL rows, not table rows.
        assert "SUM(CASE WHEN Market IS NOT NULL THEN 1 ELSE 0 END)" in dom.sql
        assert "AS sampled" in dom.sql

    def test_domain_check_on_non_nullable_uses_count_star(self):
        # For NOT NULL columns the not-null check catches all-NULL directly,
        # so the domain sampled stays as COUNT(*).
        yaml_text = textwrap.dedent("""
            name: t
            stages:
              - name: s
                columns:
                  - name: Tier
                    nullable: false
                    extensions:
                      in_set: [Gold, Silver, Bronze]
                    inputs:
                      - source: src
                        column: tier
        """)
        checks = compile_checks(yaml_text, "dimension", "t")
        dom = next(c for c in checks if c.name.startswith("Tier domain"))
        assert "COUNT(*) AS sampled" in dom.sql
        assert "SUM(CASE WHEN Tier IS NOT NULL THEN 1 ELSE 0 END) AS sampled" not in dom.sql


@pytest.mark.asyncio
class TestAllNullColumnVacuousAtRuntime:
    """Walks the runtime path end-to-end with a mocked SQL response that
    simulates an all-NULL nullable column on a populated table."""

    async def test_all_null_nullable_domain_check_flagged_vacuous(self):
        check = TestCheck(
            name="Market domain", kind="zero_rows",
            sql=(
                "SELECT SUM(CASE WHEN Market IS NOT NULL AND Market NOT IN ('A','B') "
                "THEN 1 ELSE 0 END) AS violations, "
                "SUM(CASE WHEN Market IS NOT NULL THEN 1 ELSE 0 END) AS sampled "
                "FROM t"
            ),
        )
        # 787 table rows, but ALL of them have NULL in Market → sampled = 0
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[0, 0]]}})
        results, ok = await run_checks([check], fake)
        # All-NULL column is treated as vacuous, not pass. all_passed stays
        # True because vacuous is informational, not a hard fail.
        assert results[0]["vacuous"] is True
        assert results[0]["passed"] is None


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


@pytest.mark.asyncio
class TestMutation:
    """Mutation tests: prove each check kind ACTUALLY FIRES on a violation.

    These mock the SQL result so we can simulate a violation deterministically.
    A real-data version was attempted against the live warehouse but write
    permissions (CREATE TABLE) are denied for the agent's identity, so an
    end-to-end inject-then-assert run is not feasible from here. The real-data
    mutation we DO have is f_aum_snapshot.FK_ProductID = 100% NO_PRODUCT
    sentinel — verified to FAIL the new sentinel_rate check (see PR notes).
    """

    async def test_not_null_check_catches_an_injected_null(self):
        check = TestCheck(
            name="X not null", kind="zero_rows",
            sql="SELECT SUM(CASE WHEN X IS NULL THEN 1 ELSE 0 END), COUNT(*) FROM t",
        )
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[3, 100]]}})  # 3/100 NULL
        results, ok = await run_checks([check], fake)
        assert ok is False
        assert results[0]["passed"] is False
        assert results[0]["violations"] == 3

    async def test_domain_check_catches_out_of_set_value(self):
        check = TestCheck(
            name="Segment domain", kind="zero_rows",
            sql="SELECT SUM(CASE WHEN Segment IS NOT NULL AND Segment NOT IN ('A','B') THEN 1 ELSE 0 END), COUNT(*) FROM t",
        )
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[1, 100]]}})  # 1 INVALID
        results, ok = await run_checks([check], fake)
        assert ok is False
        assert results[0]["violations"] == 1

    async def test_grain_unique_catches_duplicates(self):
        check = TestCheck(
            name="grain unique", kind="zero_rows",
            sql="SELECT (SELECT COUNT(*) FROM (SELECT k FROM t GROUP BY k HAVING COUNT(*) > 1) d), (SELECT COUNT(*) FROM t)",
        )
        fake = FakeExecuteSqlQuery({"GROUP BY": {"rows": [[2, 100]]}})  # 2 dup groups
        results, ok = await run_checks([check], fake)
        assert ok is False
        assert results[0]["violations"] == 2

    async def test_fk_orphan_catches_non_sentinel_unresolved(self):
        check = TestCheck(
            name="FK_X orphans", kind="zero_rows",
            sql="SELECT SUM(CASE WHEN d.PK IS NULL AND f.FK_X <> 'SENT' THEN 1 ELSE 0 END), COUNT(*) FROM fact f LEFT JOIN dim d ON f.FK_X = d.PK",
        )
        fake = FakeExecuteSqlQuery({"LEFT JOIN dim": {"rows": [[5, 200]]}})
        results, ok = await run_checks([check], fake)
        assert ok is False
        assert results[0]["violations"] == 5

    async def test_sentinel_rate_fails_at_or_above_threshold(self):
        # 100% sentinel — the real-world f_aum_snapshot.FK_ProductID case.
        check = TestCheck(
            name="FK_X sentinel rate < 50%", kind="sentinel_rate",
            sql="SELECT SUM(CASE WHEN FK_X = 'SENT' THEN 1 ELSE 0 END), COUNT(*) FROM t",
        )
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[787, 787]]}})
        results, ok = await run_checks([check], fake)
        assert ok is False
        assert results[0]["passed"] is False
        assert results[0]["rate"] == 1.0
        assert results[0]["violations"] == 787

    async def test_sentinel_rate_passes_below_threshold(self):
        # 1/6 ≈ 17% sentinel — healthy join.
        check = TestCheck(
            name="FK_X sentinel rate < 50%", kind="sentinel_rate",
            sql="SELECT SUM(CASE WHEN FK_X = 'SENT' THEN 1 ELSE 0 END), COUNT(*) FROM t",
        )
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[1, 6]]}})
        results, ok = await run_checks([check], fake)
        assert ok is True
        assert results[0]["passed"] is True
        assert abs(results[0]["rate"] - 1 / 6) < 1e-9

    async def test_sentinel_rate_at_exact_threshold_fails(self):
        # 50% exactly should fail (the bar is strict <).
        check = TestCheck(
            name="FK_X sentinel rate < 50%", kind="sentinel_rate",
            sql="SELECT SUM(CASE WHEN FK_X = 'SENT' THEN 1 ELSE 0 END), COUNT(*) FROM t",
        )
        fake = FakeExecuteSqlQuery({"FROM t": {"rows": [[50, 100]]}})
        results, ok = await run_checks([check], fake)
        assert ok is False
        assert results[0]["passed"] is False

    async def test_sixty_percent_sentinel_rate_respects_configured_threshold(self):
        """The same observed join health must be judged by the compiled threshold."""
        fifty = next(
            check
            for check in compile_checks(
                FACT_YAML,
                "fact",
                "f_sales_interaction",
                sentinel_rate_threshold=0.50,
            )
            if check.kind == "sentinel_rate"
        )
        sixty_five = next(
            check
            for check in compile_checks(
                FACT_YAML,
                "fact",
                "f_sales_interaction",
                sentinel_rate_threshold=0.65,
            )
            if check.kind == "sentinel_rate"
        )
        fake = FakeExecuteSqlQuery({"FROM fact.f_sales_interaction": {"rows": [[60, 100]]}})

        failed, failed_ok = await run_checks([fifty], fake)
        passed, passed_ok = await run_checks([sixty_five], fake)

        assert failed_ok is False and failed[0]["passed"] is False
        assert passed_ok is True and passed[0]["passed"] is True


class TestSentinelThresholdResolution:
    def test_environment_overrides_settings(self):
        """Operators need a run-specific override without editing shared settings."""
        assert resolve_sentinel_rate_threshold(
            {"yaml_tests": {"sentinel_rate_threshold": 0.60}},
            {"SENTINEL_RATE_THRESHOLD": "0.65"},
        ) == 0.65

    def test_settings_override_default(self):
        """A repository policy must win when no environment override is present."""
        assert resolve_sentinel_rate_threshold(
            {"yaml_tests": {"sentinel_rate_threshold": 0.60}},
            {},
        ) == 0.60

    def test_default_is_fifty_percent(self):
        """Existing engagements keep the historical guardrail when unset."""
        assert resolve_sentinel_rate_threshold({}, {}) == 0.50

    def test_out_of_range_threshold_is_rejected(self):
        """A typo must fail loudly instead of disabling the join-health guard."""
        with pytest.raises(ValueError, match="at most 1"):
            resolve_sentinel_rate_threshold({}, {"SENTINEL_RATE_THRESHOLD": "1.5"})


INCREMENTAL_YAML = textwrap.dedent(
    """
    name: f_incremental
    layer: gold
    incremental:
      filter_mode: watermark
      row_count_delta_max: 100
    stages: []
    """
)


class TestIncrementalRowCountDelta:
    def test_incremental_yaml_emits_delta_instead_of_raw_nonzero_check(self):
        """A populated table can still ingest zero rows, so incrementals need a delta."""
        checks = compile_checks(INCREMENTAL_YAML, "fact", "f_incremental")

        assert checks[0].kind == "row_count_delta"
        assert checks[0].max_delta == 100
        assert not any(check.kind == "nonzero_count" for check in checks)

    @pytest.mark.asyncio
    async def test_positive_delta_within_optional_bound_passes(self):
        """A plausible increase proves the incremental load actually added rows."""
        check = compile_checks(INCREMENTAL_YAML, "fact", "f_incremental")[0]
        results, ok = await run_checks(
            [check],
            FakeExecuteSqlQuery({"deltagen_run_metrics": {"rows": [[100, 125]]}}),
        )

        assert ok is True
        assert results[0]["delta"] == 25
        assert results[0]["passed"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("before", "after"), [(100, 100), (100, 99)])
    async def test_zero_or_negative_delta_fails(self, before, after):
        """No growth means an incremental load did no useful work or regressed."""
        check = compile_checks(INCREMENTAL_YAML, "fact", "f_incremental")[0]
        results, ok = await run_checks(
            [check],
            FakeExecuteSqlQuery(
                {"deltagen_run_metrics": {"rows": [[before, after]]}}
            ),
        )

        assert ok is False
        assert results[0]["passed"] is False

    @pytest.mark.asyncio
    async def test_positive_delta_above_optional_bound_fails(self):
        """A runaway incremental load is not plausible merely because it grew."""
        check = compile_checks(INCREMENTAL_YAML, "fact", "f_incremental")[0]
        results, ok = await run_checks(
            [check],
            FakeExecuteSqlQuery(
                {"deltagen_run_metrics": {"rows": [[100, 250]]}}
            ),
        )

        assert ok is False
        assert results[0]["delta"] == 150
        assert results[0]["passed"] is False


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


def test_check_unresolved_fks_plugin_emits_sentinel_rate_check():
    """BM plugin YAML must receive the same join-health guard as inferred FKs."""
    yaml_config = """
name: f_orders
stages:
  - name: project
    columns:
      - name: FK_CustomerID
        default: UNKNOWN
  - name: unresolved
    extensions:
      stage_plugin: check_unresolved_fks
      checks:
        - column: FK_CustomerID
          sentinel: UNKNOWN
"""

    checks = compile_checks(yaml_config, "fact", "f_orders")

    check = next(c for c in checks if c.name.startswith("FK_CustomerID sentinel rate"))
    assert check.kind == "sentinel_rate"
    assert check.threshold == 0.5
    assert "FK_CustomerID = 'UNKNOWN'" in check.sql


@pytest.mark.asyncio
async def test_check_unresolved_fks_default_threshold_rejects_majority_unresolved():
    """A 60% unresolved FK rate is a hard failure at the safe 50% default."""
    yaml_config = """
name: f_orders
stages:
  - columns:
      - name: FK_CustomerID
        default: UNKNOWN
  - extensions:
      stage_plugin: check_unresolved_fks
      checks:
        - column: FK_CustomerID
          sentinel: UNKNOWN
"""
    check = next(
        c
        for c in compile_checks(yaml_config, "fact", "f_orders")
        if c.kind == "sentinel_rate"
    )

    results, passed = await run_checks(
        [check], FakeExecuteSqlQuery({"FROM fact.f_orders": {"rows": [[60, 100]]}})
    )

    assert passed is False
    assert results[0]["passed"] is False

