"""Read-only source connectors for schema profiling (#56411).

The :class:`SourceConnector` protocol is the narrow, strictly read-only surface
the :mod:`~data_platform_agents.modelling.profiling.profiler` needs: enumerate
tables, describe a table's columns, and fetch a bounded sample of rows. Nothing
here can mutate a source — there is no write path by construction, which is the
code-enforced half of the ticket's "strictly read-only" requirement.

:class:`SqliteSourceConnector` is the concrete implementation used both for real
SQLite/file-drop sources and — pointed at an in-memory database — for the
synthetic source systems the tests profile. A production engagement would add a
sibling connector (ODBC / REST) implementing the same protocol; the profiler is
connector-agnostic.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class ColumnSchema:
    """One column as reported by the source's own catalog."""

    name: str
    data_type: str
    nullable: bool = True


@dataclass(frozen=True)
class TableSchema:
    """A table's declared shape (columns in ordinal order)."""

    name: str
    columns: tuple[ColumnSchema, ...]

    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]


@runtime_checkable
class SourceConnector(Protocol):
    """Strictly read-only view of a source system.

    Implementations MUST NOT expose any mutating operation. The profiler only
    ever calls the three read methods below plus :attr:`system_name`.
    """

    @property
    def system_name(self) -> str:
        """Logical name of the source system (e.g. ``"crm"``)."""
        ...

    def list_tables(self) -> list[str]:
        """Return the table names visible to this connection."""
        ...

    def get_schema(self, table: str) -> TableSchema:
        """Return the declared column schema for ``table``."""
        ...

    def fetch_rows(self, table: str, limit: int | None = None) -> list[dict[str, Any]]:
        """Return up to ``limit`` rows as dicts (all rows when ``limit`` is None).

        Bounded so profiling a large source stays cheap; the profiler records
        whether it saw the full table or a sample.
        """
        ...


class SqliteSourceConnector:
    """Read-only :class:`SourceConnector` over a SQLite database.

    Accepts either a path to a ``.sqlite``/``.db`` file or an already-open
    :class:`sqlite3.Connection` (used for in-memory synthetic sources in tests).
    Opens file paths in immutable mode so the connector cannot write even if a
    caller tried to.
    """

    def __init__(
        self,
        source: str | sqlite3.Connection,
        *,
        system_name: str,
    ) -> None:
        self._system_name = system_name
        if isinstance(source, sqlite3.Connection):
            self._conn = source
            self._owns_conn = False
        else:
            # Immutable open — a hard, connection-level read-only guarantee.
            uri = f"file:{source}?immutable=1"
            self._conn = sqlite3.connect(uri, uri=True)
            self._owns_conn = True
        self._conn.row_factory = sqlite3.Row

    @property
    def system_name(self) -> str:
        return self._system_name

    def list_tables(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        ).fetchall()
        return [r["name"] for r in rows]

    def get_schema(self, table: str) -> TableSchema:
        self._assert_known_table(table)
        # PRAGMA table_info is safe: the table name is validated against the
        # real table list first, so it can't be an injection vector.
        info = self._conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        columns = tuple(
            ColumnSchema(
                name=row["name"],
                data_type=(row["type"] or "").upper() or "UNKNOWN",
                nullable=not bool(row["notnull"]),
            )
            for row in info
        )
        return TableSchema(name=table, columns=columns)

    def fetch_rows(self, table: str, limit: int | None = None) -> list[dict[str, Any]]:
        self._assert_known_table(table)
        sql = f'SELECT * FROM "{table}"'
        if limit is not None:
            sql += " LIMIT ?"
            rows = self._conn.execute(sql, (limit,)).fetchall()
        else:
            rows = self._conn.execute(sql).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        if self._owns_conn:
            self._conn.close()

    def _assert_known_table(self, table: str) -> None:
        if table not in self.list_tables():
            raise ValueError(
                f"Unknown table {table!r} in source {self._system_name!r}"
            )


class QueryClient(Protocol):
    """The narrow SQL surface :class:`FabricSourceConnector` needs.

    Satisfied by the build suite's ``LakehouseQuery`` (``query(sql, params) ->
    list[dict]``) and by any test fake with the same shape — so the connector is
    unit-testable without a live Fabric endpoint.
    """

    def query(
        self, sql: str, params: tuple[Any, ...] | None = None
    ) -> list[dict[str, Any]]:
        ...


class FabricSourceConnector:
    """Read-only :class:`SourceConnector` over a Microsoft Fabric SQL endpoint.

    Reads schemas from ``INFORMATION_SCHEMA`` and data via ``SELECT TOP`` through
    an injected :class:`QueryClient` (the build suite's ``LakehouseQuery``, which
    authenticates to the Fabric SQL endpoint with an AAD token). This is the
    production sibling of :class:`SqliteSourceConnector`: the profiler and the
    modelling agents run against real Fabric schemas + data through the same
    protocol, with no code change.

    Only SELECT/INFORMATION_SCHEMA reads are issued — there is no write path.
    Table names are validated against the live table list before being
    interpolated into a ``SELECT TOP`` (which can't be parameterized), so a table
    argument can't be an injection vector.
    """

    def __init__(
        self,
        query_client: QueryClient,
        *,
        system_name: str,
        schema: str = "dbo",
    ) -> None:
        self._query = query_client
        self._system_name = system_name
        self._schema = schema

    @classmethod
    def from_fabric(
        cls,
        *,
        system_name: str,
        endpoint: Any | None = None,
        schema: str = "dbo",
    ) -> "FabricSourceConnector":
        """Build over a real Fabric SQL endpoint (lazily imports LakehouseQuery).

        Requires the Fabric SQL endpoint env vars + an authenticated session
        (``az login`` / a service principal) at call time.
        """
        # Lazy import keeps modelling decoupled from the build suite at import
        # time and avoids the pyodbc/AAD dependency until real Fabric is used.
        from ...build.tools.lakehouse_query import LakehouseQuery

        return cls(LakehouseQuery(endpoint), system_name=system_name, schema=schema)

    @property
    def system_name(self) -> str:
        return self._system_name

    def list_tables(self) -> list[str]:
        rows = self._query.query(
            "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_TYPE = 'BASE TABLE' AND TABLE_SCHEMA = ? "
            "ORDER BY TABLE_NAME",
            (self._schema,),
        )
        return [r["TABLE_NAME"] for r in rows]

    def get_schema(self, table: str) -> TableSchema:
        self._assert_known_table(table)
        rows = self._query.query(
            "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE "
            "FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? "
            "ORDER BY ORDINAL_POSITION",
            (self._schema, table),
        )
        columns = tuple(
            ColumnSchema(
                name=r["COLUMN_NAME"],
                data_type=(r["DATA_TYPE"] or "").upper() or "UNKNOWN",
                nullable=str(r.get("IS_NULLABLE", "YES")).upper() == "YES",
            )
            for r in rows
        )
        return TableSchema(name=table, columns=columns)

    def fetch_rows(self, table: str, limit: int | None = None) -> list[dict[str, Any]]:
        self._assert_known_table(table)
        # table is validated against the live list above; identifier is bracket-
        # quoted. TOP takes an int literal (not parameterizable) — cast hard.
        ident = f"[{self._schema}].[{table}]"
        if limit is not None:
            sql = f"SELECT TOP {int(limit)} * FROM {ident}"
        else:
            sql = f"SELECT * FROM {ident}"
        return self._query.query(sql)

    def _assert_known_table(self, table: str) -> None:
        if table not in self.list_tables():
            raise ValueError(
                f"Unknown table {table!r} in source {self._system_name!r}"
            )
