"""Tests for the LakehouseQuery wiring.

We don't have a real Fabric SQL endpoint, so these tests verify:
  - Construction reads config from env
  - The AAD token byte encoding matches the ODBC SQL_COPT_SS_ACCESS_TOKEN shape
  - SQL builders produce the expected statements and parameters
  - Convenience accessors (get_run_metrics, get_dq_violations, ...) pass
    arguments correctly to the underlying query() / scalar() methods

The _connect() call (which requires pyodbc + a real driver) is mocked.
"""

from __future__ import annotations

import struct
from unittest.mock import MagicMock, patch

import pytest

from data_platform_agents.build.tools.lakehouse_query import (
    LakehouseEndpoint,
    LakehouseQuery,
)


@pytest.fixture
def lq(monkeypatch):
    """A LakehouseQuery with credentials + endpoint mocked."""
    monkeypatch.setenv("FABRIC_SQL_ENDPOINT_SERVER", "myserver.dw.fabric")
    monkeypatch.setenv("FABRIC_SQL_ENDPOINT_DATABASE", "log")
    fake_token = MagicMock()
    fake_token.token = "abc.def.ghi"
    with patch("data_platform_agents.build.tools.lakehouse_query.DefaultAzureCredential") as cred:
        cred.return_value.get_token.return_value = fake_token
        yield LakehouseQuery()


# =============================================================================
# Configuration + AAD token encoding
# =============================================================================


class TestConfiguration:
    def test_constructor_reads_env(self, lq):
        assert lq.endpoint.server == "myserver.dw.fabric"
        assert lq.endpoint.database == "log"

    def test_missing_env_raises(self, monkeypatch):
        monkeypatch.delenv("FABRIC_SQL_ENDPOINT_SERVER", raising=False)
        monkeypatch.delenv("FABRIC_SQL_ENDPOINT_DATABASE", raising=False)
        with pytest.raises(ValueError, match="SQL endpoint not configured"):
            LakehouseQuery()

    def test_explicit_endpoint_overrides_env(self, monkeypatch):
        ep = LakehouseEndpoint(server="custom.dw.fabric", database="silver")
        with patch("data_platform_agents.build.tools.lakehouse_query.DefaultAzureCredential"):
            lq = LakehouseQuery(endpoint=ep)
        assert lq.endpoint.server == "custom.dw.fabric"
        assert lq.endpoint.database == "silver"


class TestAADTokenEncoding:
    def test_encoding_matches_odbc_attribute_format(self, lq):
        """ODBC SQL_COPT_SS_ACCESS_TOKEN expects: <u32 length><utf-16-le token>."""
        raw = lq._aad_token_bytes()
        # First 4 bytes are little-endian u32 length
        (length,) = struct.unpack("<I", raw[:4])
        # Remaining bytes are utf-16-le encoded token text
        token_bytes = raw[4:]
        assert len(token_bytes) == length
        assert token_bytes.decode("utf-16-le") == "abc.def.ghi"


# =============================================================================
# Generic query() and scalar()
# =============================================================================


class TestQueryAndScalar:
    def test_query_returns_rows_as_dicts(self, lq):
        cursor = MagicMock()
        cursor.description = [("id",), ("name",)]
        cursor.fetchall.return_value = [(1, "alpha"), (2, "beta")]
        conn = MagicMock()
        conn.cursor.return_value = cursor
        conn.__enter__ = MagicMock(return_value=conn)
        conn.__exit__ = MagicMock(return_value=False)

        with patch.object(lq, "_connect", return_value=conn):
            rows = lq.query("SELECT id, name FROM t")

        assert rows == [{"id": 1, "name": "alpha"}, {"id": 2, "name": "beta"}]
        cursor.execute.assert_called_once_with("SELECT id, name FROM t", ())

    def test_query_passes_params(self, lq):
        cursor = MagicMock()
        cursor.description = [("c",)]
        cursor.fetchall.return_value = []
        conn = MagicMock()
        conn.cursor.return_value = cursor
        conn.__enter__ = MagicMock(return_value=conn)
        conn.__exit__ = MagicMock(return_value=False)

        with patch.object(lq, "_connect", return_value=conn):
            lq.query("SELECT 1 WHERE x = ?", ("foo",))

        cursor.execute.assert_called_once_with("SELECT 1 WHERE x = ?", ("foo",))

    def test_scalar_returns_first_value_of_first_row(self, lq):
        with patch.object(lq, "query", return_value=[{"col": 42}]):
            assert lq.scalar("SELECT 1") == 42

    def test_scalar_empty_result_returns_none(self, lq):
        with patch.object(lq, "query", return_value=[]):
            assert lq.scalar("SELECT 1") is None


# =============================================================================
# Convenience accessors
# =============================================================================


class TestRunMetricsAccessor:
    def test_load_id_filter(self, lq):
        with patch.object(lq, "query", return_value=[{"x": 1}]) as q:
            lq.get_run_metrics("d_x", load_id="L1")
        sql, params = q.call_args.args
        assert "WHERE table_name = ? AND load_id = ?" in sql
        assert params == ("d_x", "L1")

    def test_recent_runs_when_no_load_id(self, lq):
        with patch.object(lq, "query", return_value=[]) as q:
            lq.get_run_metrics("d_x")
        sql, params = q.call_args.args
        assert "TOP 10" in sql
        assert "ORDER BY started_at DESC" in sql
        assert params == ("d_x",)


class TestDqViolationsAccessor:
    def test_returns_three_violation_categories(self, lq):
        calls = []

        def fake_query(sql, params=None):
            calls.append((sql, params))
            if "deltagen_dq_nulls" in sql:
                return [{"col": "a"}]
            if "deltagen_dq_invalid" in sql:
                return [{"col": "b"}, {"col": "c"}]
            if "deltagen_unresolved_fks" in sql:
                return []
            return []

        with patch.object(lq, "query", side_effect=fake_query):
            v = lq.get_dq_violations("d_x", load_id="L1")

        assert set(v) == {"nulls", "invalid", "unresolved_fks"}
        assert len(v["nulls"]) == 1
        assert len(v["invalid"]) == 2
        assert v["unresolved_fks"] == []

    def test_partial_missing_tables_yield_empty_lists(self, lq):
        """One dq_* table missing → empty list for that kind; others populated.

        Regression guard for ADO #56366: Meridian-shaped log layouts that
        ship some but not all deltagen_dq_* tables should still report the
        violations that ARE available.
        """
        def fake_query(sql, params=None):
            if "deltagen_dq_nulls" in sql:
                raise RuntimeError(
                    "('42S02', \"[42S02] [Microsoft]...Invalid object name 'log.deltagen_dq_nulls'.\")"
                )
            if "deltagen_dq_invalid" in sql:
                return [{"col": "b"}]
            if "deltagen_unresolved_fks" in sql:
                return [{"col": "c"}, {"col": "d"}]
            return []

        with patch.object(lq, "query", side_effect=fake_query):
            v = lq.get_dq_violations("d_x", load_id="L1")
        assert v["nulls"] == []
        assert len(v["invalid"]) == 1
        assert len(v["unresolved_fks"]) == 2

    def test_all_missing_tables_yield_all_empty(self, lq):
        """All three dq_* tables missing (Meridian today) → all-empty dict;
        no exception bubbles, no warning needed."""
        def fake_query(sql, params=None):
            raise RuntimeError(
                "('42S02', \"[42S02] Invalid object name (some dq table).\")"
            )

        with patch.object(lq, "query", side_effect=fake_query):
            v = lq.get_dq_violations("d_x", load_id="L1")
        assert v == {"nulls": [], "invalid": [], "unresolved_fks": []}

    def test_non_missing_object_error_still_raises(self, lq):
        """Permission denied / network failure on one table must NOT be
        swallowed — only the specific 'Invalid object name' / 42S02 case is
        tolerated."""
        def fake_query(sql, params=None):
            if "deltagen_dq_nulls" in sql:
                return [{"col": "a"}]
            if "deltagen_dq_invalid" in sql:
                raise PermissionError("connection refused")
            return []

        with patch.object(lq, "query", side_effect=fake_query):
            with pytest.raises(PermissionError):
                lq.get_dq_violations("d_x", load_id="L1")


class TestSimpleAccessors:
    def test_get_row_count(self, lq):
        with patch.object(lq, "scalar", return_value=999) as s:
            count = lq.get_row_count("gold", "d_x")
        assert count == 999
        assert "[gold].[d_x]" in s.call_args.args[0]
        assert "COUNT_BIG" in s.call_args.args[0]

    def test_get_row_count_none_becomes_zero(self, lq):
        with patch.object(lq, "scalar", return_value=None):
            assert lq.get_row_count("g", "t") == 0

    def test_get_columns_returns_ordered_names(self, lq):
        rows = [{"COLUMN_NAME": "a"}, {"COLUMN_NAME": "b"}, {"COLUMN_NAME": "c"}]
        with patch.object(lq, "query", return_value=rows):
            cols = lq.get_columns("gold", "d_x")
        assert cols == ["a", "b", "c"]

    def test_get_duplicate_count_uses_group_by_having(self, lq):
        with patch.object(lq, "scalar", return_value=5) as s:
            dup = lq.get_duplicate_count("gold", "d_x", ["id_col"])
        assert dup == 5
        sql = s.call_args.args[0]
        assert "GROUP BY [id_col]" in sql
        assert "HAVING COUNT(*) > 1" in sql

    def test_get_duplicate_count_no_keys_returns_zero(self, lq):
        # Empty key list short-circuits without querying
        with patch.object(lq, "scalar") as s:
            assert lq.get_duplicate_count("gold", "d_x", []) == 0
        s.assert_not_called()

    def test_get_null_count(self, lq):
        with patch.object(lq, "scalar", return_value=3) as s:
            n = lq.get_null_count("gold", "d_x", "name")
        assert n == 3
        sql = s.call_args.args[0]
        assert "[name] IS NULL" in sql

    def test_get_column_sum_with_where(self, lq):
        with patch.object(lq, "scalar", return_value=12345.67) as s:
            total = lq.get_column_sum("gold", "d_x", "fum", where="month = '2026-03'")
        assert total == 12345.67
        sql = s.call_args.args[0]
        assert "SUM" in sql
        assert "WHERE month = '2026-03'" in sql

    def test_get_column_sum_without_where(self, lq):
        with patch.object(lq, "scalar", return_value=100.0) as s:
            lq.get_column_sum("gold", "d_x", "fum")
        sql = s.call_args.args[0]
        assert "WHERE" not in sql

    def test_get_column_sum_none_becomes_zero_float(self, lq):
        with patch.object(lq, "scalar", return_value=None):
            assert lq.get_column_sum("g", "t", "c") == 0.0
