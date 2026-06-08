"""SQL-endpoint query helpers for the Observer and Reconciler agents.

Each Fabric lakehouse exposes a read-only SQL endpoint (TDS). The Observer
reads run metrics + DQ violations; the Reconciler reads gold tables for
spec-based validation. Both go through this module so we have one auth
path and one row-shape convention (list of plain dicts).

Authentication: Microsoft Entra service principal via DefaultAzureCredential.
The SQL endpoint accepts AAD tokens with audience ``https://database.windows.net``.

Requires the ``ODBC Driver 18 for SQL Server`` to be installed. On macOS:
    brew tap microsoft/mssql-release && brew install msodbcsql18
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from typing import Any

import structlog
from azure.identity import DefaultAzureCredential

logger = structlog.get_logger()


# AAD token audience for the SQL endpoint
_SQL_SCOPE = "https://database.windows.net/.default"


@dataclass
class LakehouseEndpoint:
    """Connection info for a lakehouse SQL endpoint."""

    server: str   # e.g. "<guid>.datawarehouse.fabric.microsoft.com"
    database: str  # lakehouse name, e.g. "silver"


class LakehouseQuery:
    """Read-only query client for a Fabric lakehouse SQL endpoint."""

    def __init__(self, endpoint: LakehouseEndpoint | None = None):
        self.endpoint = endpoint or LakehouseEndpoint(
            server=os.environ.get("FABRIC_SQL_ENDPOINT_SERVER", ""),
            database=os.environ.get("FABRIC_SQL_ENDPOINT_DATABASE", ""),
        )
        if not self.endpoint.server or not self.endpoint.database:
            raise ValueError(
                "SQL endpoint not configured. Set FABRIC_SQL_ENDPOINT_SERVER and "
                "FABRIC_SQL_ENDPOINT_DATABASE, or pass a LakehouseEndpoint explicitly."
            )
        self.credential = DefaultAzureCredential()
        self.log = logger.bind(component="lakehouse_query", server=self.endpoint.server)

    def _aad_token_bytes(self) -> bytes:
        """Get an AAD access token in the ODBC-attribute binary format.

        ODBC's SQL_COPT_SS_ACCESS_TOKEN attribute expects ``<u32 token_len><utf-16-le token>``.
        """
        token = self.credential.get_token(_SQL_SCOPE).token
        token_bytes = token.encode("utf-16-le")
        return struct.pack(f"<I{len(token_bytes)}s", len(token_bytes), token_bytes)

    def _connect(self):
        """Open an ODBC connection authenticated with an AAD bearer token.

        Imported lazily so pyodbc isn't a hard dependency for the rest of
        the agents package — only Observer/Reconciler need it.
        """
        try:
            import pyodbc
        except ImportError as e:
            raise RuntimeError(
                "pyodbc is required for LakehouseQuery. "
                "Install with `pip install pyodbc`."
            ) from e

        conn_str = (
            "Driver={ODBC Driver 18 for SQL Server};"
            f"Server={self.endpoint.server};"
            f"Database={self.endpoint.database};"
            "Encrypt=yes;"
            "TrustServerCertificate=no;"
        )
        # SQL_COPT_SS_ACCESS_TOKEN = 1256
        return pyodbc.connect(conn_str, attrs_before={1256: self._aad_token_bytes()})

    def query(self, sql: str, params: tuple[Any, ...] | None = None) -> list[dict[str, Any]]:
        """Run a SELECT and return rows as a list of dicts."""
        self.log.info("query", sql_preview=sql[:120])
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(sql, params or ())
            columns = [c[0] for c in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def scalar(self, sql: str, params: tuple[Any, ...] | None = None) -> Any:
        """Run a SELECT expected to return a single value (one row, one column)."""
        rows = self.query(sql, params)
        if not rows:
            return None
        return next(iter(rows[0].values()))

    # =========================================================================
    # Convenience accessors used by Observer + Reconciler
    # =========================================================================

    def get_run_metrics(self, table_name: str, load_id: str | None = None) -> list[dict[str, Any]]:
        """Read rows from the logging.deltagen_run_metrics table.

        If ``load_id`` is provided, only that run; otherwise the most recent 10
        runs for the given table, newest first.
        """
        if load_id:
            return self.query(
                "SELECT * FROM log.deltagen_run_metrics WHERE table_name = ? AND load_id = ?",
                (table_name, load_id),
            )
        return self.query(
            "SELECT TOP 10 * FROM log.deltagen_run_metrics WHERE table_name = ? "
            "ORDER BY started_at DESC",
            (table_name,),
        )

    def get_dq_violations(self, table_name: str, load_id: str) -> dict[str, list[dict[str, Any]]]:
        """Fetch null + invalid + unresolved-FK DQ violations for one run.

        Each violation table is queried independently. A missing table
        (``42S02 Invalid object name``) is logged at info level and yields
        an empty list for that kind — so engagement-specific log layouts
        that don't ship one of these tables (e.g. Meridian, which has its
        own ``silver_dq_*`` shape) still report whatever IS available
        instead of collapsing the whole log layer to "unavailable".
        Non-missing-object errors still raise. (ADO #56366.)
        """
        queries = [
            ("nulls",          "log.deltagen_dq_nulls"),
            ("invalid",        "log.deltagen_dq_invalid"),
            ("unresolved_fks", "log.deltagen_unresolved_fks"),
        ]
        results: dict[str, list[dict[str, Any]]] = {}
        for key, table in queries:
            try:
                results[key] = self.query(
                    f"SELECT * FROM {table} WHERE table_name = ? AND load_id = ?",
                    (table_name, load_id),
                )
            except Exception as e:
                msg = str(e)
                if "Invalid object name" in msg or "42S02" in msg:
                    self.log.info("dq_table_unavailable", table=table)
                    results[key] = []
                else:
                    raise
        return results

    def get_row_count(self, schema: str, table_name: str) -> int:
        """Total row count for a table. Used by Reconciler row-count assertions."""
        result = self.scalar(f"SELECT COUNT_BIG(*) AS n FROM [{schema}].[{table_name}]")
        return int(result) if result is not None else 0

    def get_columns(self, schema: str, table_name: str) -> list[str]:
        """Column names in declaration order. Used by Reconciler expected_columns check."""
        rows = self.query(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? "
            "ORDER BY ORDINAL_POSITION",
            (schema, table_name),
        )
        return [r["COLUMN_NAME"] for r in rows]

    def get_duplicate_count(
        self, schema: str, table_name: str, key_columns: list[str]
    ) -> int:
        """Count of duplicate natural-key groups in a table. Used by unique_keys assertion."""
        if not key_columns:
            return 0
        cols = ", ".join(f"[{c}]" for c in key_columns)
        result = self.scalar(
            f"SELECT COUNT_BIG(*) FROM ("
            f"  SELECT {cols} FROM [{schema}].[{table_name}] "
            f"  GROUP BY {cols} HAVING COUNT(*) > 1"
            f") d"
        )
        return int(result) if result is not None else 0

    def get_null_count(self, schema: str, table_name: str, column: str) -> int:
        """Null count for a single column. Used by not_null_columns assertion."""
        result = self.scalar(
            f"SELECT COUNT_BIG(*) FROM [{schema}].[{table_name}] WHERE [{column}] IS NULL"
        )
        return int(result) if result is not None else 0

    def get_column_sum(
        self, schema: str, table_name: str, column: str, where: str = ""
    ) -> float:
        """Sum of a numeric column, with an optional WHERE clause (no params)."""
        sql = f"SELECT SUM(CAST([{column}] AS DECIMAL(38,4))) FROM [{schema}].[{table_name}]"
        if where:
            sql += f" WHERE {where}"
        result = self.scalar(sql)
        return float(result) if result is not None else 0.0
