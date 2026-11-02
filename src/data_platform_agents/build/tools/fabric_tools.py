"""Microsoft Fabric integration tools for notebook execution and testing.

This module provides tools for agents to interact with Microsoft Fabric:
- Execute notebooks (for pipeline validation)
- Get notebook execution results
- Query lakehouse tables (schema, data samples)
- Run Spark SQL for testing
- Create / delete / list workspaces (for agent workspace pool management)
- Upload Fabric items (notebooks, lakehouses, semantic models)
- Upload files to lakehouse Files/ area (YAMLs, libs.zip)

Authentication uses Azure AD / service principal credentials.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

import httpx
import structlog
from azure.identity import DefaultAzureCredential

from ...core.tools import tool

logger = structlog.get_logger()

# Fabric API base URL
FABRIC_API_BASE = "https://api.fabric.microsoft.com/v1"
SQL_COPT_SS_ACCESS_TOKEN = 1256  # pyodbc connection attribute for AAD access token
SQL_TOKEN_RESOURCE = "https://database.windows.net/.default"


def _coerce(value: Any) -> Any:
    """Make a pyodbc row value JSON-serialisable."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)
# OneLake (Fabric storage) base — for direct file uploads to lakehouse Files/
ONELAKE_API_BASE = "https://onelake.dfs.fabric.microsoft.com"


# =============================================================================
# Data classes for the new methods
# =============================================================================


@dataclass
class WorkspaceInfo:
    """A Fabric workspace."""

    id: str
    name: str
    capacity_id: str | None = None
    description: str = ""


@dataclass
class ItemInfo:
    """A Fabric item (notebook, lakehouse, semantic model, etc.)."""

    id: str
    name: str
    type: str  # "Notebook" | "Lakehouse" | "SemanticModel" | ...
    workspace_id: str


class NotebookRunStatus(Enum):
    """Status of a notebook run."""

    NOT_STARTED = "NotStarted"
    IN_PROGRESS = "InProgress"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"
    DEDUPED = "Deduped"


@dataclass
class NotebookRunResult:
    """Result of a notebook execution."""

    run_id: str
    status: NotebookRunStatus
    start_time: datetime | None = None
    end_time: datetime | None = None
    duration_seconds: int | None = None
    error_message: str | None = None
    output: dict[str, Any] = field(default_factory=dict)

    @property
    def success(self) -> bool:
        """Whether the run completed successfully."""
        return self.status == NotebookRunStatus.COMPLETED

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "run_id": self.run_id,
            "status": self.status.value,
            "success": self.success,
            "duration_seconds": self.duration_seconds,
            "error_message": self.error_message,
            "output": self.output,
        }


@dataclass
class TableSchema:
    """Schema information for a lakehouse table."""

    name: str
    columns: list[dict[str, str]]  # [{"name": "col1", "type": "string"}, ...]
    row_count: int | None = None
    last_modified: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "name": self.name,
            "columns": self.columns,
            "row_count": self.row_count,
            "last_modified": str(self.last_modified) if self.last_modified else None,
        }


class FabricClient:
    """Client for Microsoft Fabric operations.

    Handles authentication and provides methods for:
    - Notebook execution
    - Lakehouse queries
    - Workspace management

    Uses Fabric REST API and optionally semantic-link for Spark operations.
    """

    def __init__(
        self,
        workspace_id: str | None = None,
        lakehouse_id: str | None = None,
    ):
        """Initialize Fabric client.

        Args:
            workspace_id: Fabric workspace ID (or set FABRIC_WORKSPACE_ID env var)
            lakehouse_id: Default lakehouse ID (or set FABRIC_LAKEHOUSE_ID env var)
        """
        self.workspace_id = workspace_id or os.environ.get("FABRIC_WORKSPACE_ID")
        self.lakehouse_id = lakehouse_id or os.environ.get("FABRIC_LAKEHOUSE_ID")
        self.credential = DefaultAzureCredential()
        self.log = logger.bind(component="fabric_client")

        if not self.workspace_id:
            raise ValueError(
                "Fabric workspace ID not configured. Set FABRIC_WORKSPACE_ID environment variable."
            )

    def _get_token(self) -> str:
        """Get Azure AD token for Fabric API."""
        # Fabric uses the Power BI scope
        token = self.credential.get_token("https://api.fabric.microsoft.com/.default")
        return token.token

    def _get_headers(self) -> dict[str, str]:
        """Get headers for API requests."""
        return {
            "Authorization": f"Bearer {self._get_token()}",
            "Content-Type": "application/json",
        }

    async def execute_notebook(
        self,
        notebook_id: str,
        parameters: dict[str, Any] | None = None,
        timeout_seconds: int = 600,
        poll_interval_seconds: int = 10,
        default_lakehouse: dict[str, Any] | None = None,
        environment: dict[str, Any] | None = None,
    ) -> NotebookRunResult:
        """Execute a notebook and wait for completion.

        Args:
            notebook_id: ID of the notebook to execute
            parameters: Parameters to pass to the notebook
            timeout_seconds: Maximum time to wait for completion
            poll_interval_seconds: Interval between status checks
            default_lakehouse: optional ``{"name", "id", "workspaceId"}``
                binding sent as ``executionData.configuration.defaultLakehouse``.
            environment: optional ``{"id", "workspaceId"}`` binding sent as
                ``executionData.configuration.environment``.
                Both bindings are required for git-synced notebooks, whose
                committed metadata carries the ORIGIN workspace's ids
                (placeholder workspace + stale lakehouse/environment) — without
                them the session runs unbound (no custom env → missing libs).

        Returns:
            NotebookRunResult with status and output
        """
        self.log.info("executing_notebook", notebook_id=notebook_id)

        # Start the notebook run
        run_id = await self._start_notebook_run(notebook_id, parameters,
                                                default_lakehouse, environment)
        self.log.info("notebook_run_started", run_id=run_id)

        # Poll for completion
        start_time = time.time()
        while True:
            result = await self._get_notebook_run_status(run_id, notebook_id=notebook_id)

            if result.status in (
                NotebookRunStatus.COMPLETED,
                NotebookRunStatus.FAILED,
                NotebookRunStatus.CANCELLED,
            ):
                self.log.info(
                    "notebook_run_completed",
                    run_id=run_id,
                    status=result.status.value,
                    duration=result.duration_seconds,
                )
                return result

            elapsed = time.time() - start_time
            if elapsed > timeout_seconds:
                self.log.error("notebook_run_timeout", run_id=run_id, elapsed=elapsed)
                return NotebookRunResult(
                    run_id=run_id,
                    status=NotebookRunStatus.FAILED,
                    error_message=f"Timeout after {timeout_seconds} seconds",
                )

            await asyncio.sleep(poll_interval_seconds)

    async def _start_notebook_run(
        self,
        notebook_id: str,
        parameters: dict[str, Any] | None = None,
        default_lakehouse: dict[str, Any] | None = None,
        environment: dict[str, Any] | None = None,
    ) -> str:
        """Start a notebook run.

        Uses the Fabric Items API to run a notebook.

        Args:
            notebook_id: Notebook item ID
            parameters: Notebook parameters
            default_lakehouse: optional defaultLakehouse configuration binding
            environment: optional environment configuration binding

        Returns:
            Run ID
        """
        url = f"{FABRIC_API_BASE}/workspaces/{self.workspace_id}/items/{notebook_id}/jobs/instances"

        # Fabric's Run Notebook API requires parameters as {name: {value, type}} —
        # not raw {name: value}. Translate.
        def _to_fabric_param(v: Any) -> dict[str, str]:
            if isinstance(v, bool):
                return {"value": "true" if v else "false", "type": "bool"}
            if isinstance(v, int):
                return {"value": str(v), "type": "int"}
            if isinstance(v, float):
                return {"value": str(v), "type": "float"}
            return {"value": str(v), "type": "string"}

        payload: dict[str, Any] = {"executionData": {}}
        if parameters:
            payload["executionData"]["parameters"] = {
                k: _to_fabric_param(v) for k, v in parameters.items()
            }
        configuration: dict[str, Any] = {}
        if default_lakehouse:
            configuration["defaultLakehouse"] = default_lakehouse
        if environment:
            configuration["environment"] = environment
        if configuration:
            payload["executionData"]["configuration"] = configuration

        async with httpx.AsyncClient() as client:
            response = await client.post(
                url,
                headers=self._get_headers(),
                json=payload,
                params={"jobType": "RunNotebook"},
            )

            if response.status_code == 202:
                # Get run ID from Location header
                location = response.headers.get("Location", "")
                # Location format: .../jobs/instances/{runId}
                run_id = location.split("/")[-1] if location else "unknown"
                return run_id

            response.raise_for_status()
            data = response.json()
            return data.get("id", "unknown")

    async def _get_notebook_run_status(
        self, run_id: str, notebook_id: str | None = None
    ) -> NotebookRunResult:
        """Get the status of a notebook run.

        Args:
            run_id: Run ID from execute_notebook
            notebook_id: The notebook item ID. Required — the Fabric job
                instance endpoint is scoped to the item:
                /workspaces/{ws}/items/{itemId}/jobs/instances/{runId}.
                Without it the URL 404s and the run never appears to complete.

        Returns:
            NotebookRunResult with current status
        """
        # Job instance status is scoped to the notebook item. Omitting the
        # itemId yields a 404 which the poller would misread as NOT_STARTED,
        # causing it to spin until timeout even though the run had finished.
        if notebook_id:
            url = (
                f"{FABRIC_API_BASE}/workspaces/{self.workspace_id}"
                f"/items/{notebook_id}/jobs/instances/{run_id}"
            )
        else:
            url = f"{FABRIC_API_BASE}/workspaces/{self.workspace_id}/items/jobs/instances/{run_id}"

        async with httpx.AsyncClient() as client:
            response = await client.get(url, headers=self._get_headers())

            if response.status_code == 404:
                return NotebookRunResult(
                    run_id=run_id,
                    status=NotebookRunStatus.NOT_STARTED,
                )

            response.raise_for_status()
            data = response.json()

            status_str = data.get("status", "Unknown")
            try:
                status = NotebookRunStatus(status_str)
            except ValueError:
                status = NotebookRunStatus.IN_PROGRESS

            # Parse times
            start_time = None
            end_time = None
            if data.get("startTimeUtc"):
                start_time = datetime.fromisoformat(
                    data["startTimeUtc"].replace("Z", "+00:00")
                )
            if data.get("endTimeUtc"):
                end_time = datetime.fromisoformat(
                    data["endTimeUtc"].replace("Z", "+00:00")
                )

            duration = None
            if start_time and end_time:
                duration = int((end_time - start_time).total_seconds())

            return NotebookRunResult(
                run_id=run_id,
                status=status,
                start_time=start_time,
                end_time=end_time,
                duration_seconds=duration,
                error_message=data.get("failureReason"),
                output=data.get("output", {}),
            )

    async def get_notebook_output(self, run_id: str) -> dict[str, Any]:
        """Get the output of a completed notebook run.

        Args:
            run_id: Run ID

        Returns:
            Output dictionary with cell outputs and variables
        """
        result = await self._get_notebook_run_status(run_id)
        return result.output

    async def list_lakehouse_tables(
        self, lakehouse_id: str | None = None
    ) -> list[dict[str, Any]]:
        """List all tables in a lakehouse.

        Args:
            lakehouse_id: Lakehouse ID (uses default if not provided)

        Returns:
            List of table info dicts
        """
        lh_id = lakehouse_id or self.lakehouse_id
        if not lh_id:
            raise ValueError("Lakehouse ID not configured")

        url = f"{FABRIC_API_BASE}/workspaces/{self.workspace_id}/lakehouses/{lh_id}/tables"

        async with httpx.AsyncClient() as client:
            response = await client.get(url, headers=self._get_headers())
            response.raise_for_status()
            data = response.json()

            return data.get("data", [])

    async def get_table_schema(
        self,
        table_name: str,
        schema_name: str = "dbo",
        lakehouse_id: str | None = None,
    ) -> TableSchema:
        """Get basic schema information for a lakehouse table.

        Uses OneLake DFS to confirm the table directory exists at
        ``Tables/<schema>/<table>``. Returns the table's path; column-level
        schema is NOT included (requires SQL endpoint or DAX query — covered
        by ADO #55651 follow-up).

        Args:
            table_name: Name of the table
            schema_name: Schema name (default: dbo)
            lakehouse_id: Lakehouse ID (uses default if not provided)

        Returns:
            TableSchema with name + path (columns list will be empty).
        """
        lh_id = lakehouse_id or self.lakehouse_id
        if not lh_id:
            raise ValueError("Lakehouse ID not configured")

        # OneLake DFS: list the table directory
        url = (
            f"{ONELAKE_API_BASE}/{self.workspace_id}"
            f"?resource=filesystem&recursive=false"
            f"&directory={lh_id}/Tables/{schema_name}/{table_name}"
        )
        storage_token = self.credential.get_token("https://storage.azure.com/.default").token
        headers = {"Authorization": f"Bearer {storage_token}"}

        async with httpx.AsyncClient() as client:
            response = await client.get(url, headers=headers)
            if response.status_code == 404:
                raise FileNotFoundError(
                    f"Table {schema_name}.{table_name} not found in lakehouse {lh_id}"
                )
            response.raise_for_status()
            data = response.json()

            return TableSchema(
                name=f"{schema_name}.{table_name}",
                # Column-level schema deferred — needs SQL endpoint query (ADO #55651 follow-up).
                # The validator agent can still verify table existence and basic structure.
                columns=[],
                row_count=None,
            )

    async def execute_sql_query(
        self,
        sql: str,
        database: str | None = None,
        server: str | None = None,
        max_rows: int = 1000,
    ) -> dict[str, Any]:
        """Run a T-SQL query against the Fabric SQL endpoint (#55663).

        Connects via pyodbc + ODBC Driver 18 + AAD access token. This is the
        canonical way to query lakehouse / warehouse data — works for both
        DDL-style introspection (INFORMATION_SCHEMA) and data queries
        (SELECT, COUNT, joins).

        Args:
            sql: T-SQL query (read-only is recommended)
            database: SQL endpoint database name (default: FABRIC_SQL_DATABASE
                env var, or the lakehouse name resolved at runtime)
            server: SQL endpoint hostname (default: FABRIC_SQL_ENDPOINT_SERVER)
            max_rows: Hard cap on rows returned

        Returns:
            {columns: [str], rows: [[Any]], row_count: int, truncated: bool}
            or {error: str} on failure.
        """
        server = server or os.environ.get("FABRIC_SQL_ENDPOINT_SERVER")
        database = (
            database
            or os.environ.get("FABRIC_SQL_ENDPOINT_DATABASE")
            or os.environ.get("FABRIC_SQL_DATABASE")
        )
        if not server:
            return {"error": "FABRIC_SQL_ENDPOINT_SERVER not configured"}
        if not database:
            return {"error": "FABRIC_SQL_ENDPOINT_DATABASE not configured (lakehouse name)"}

        # LLM tool callers sometimes pass max_rows as a string ("1000"); coerce
        # so the `i >= max_rows` comparison in the fetch loop doesn't TypeError.
        try:
            max_rows = int(max_rows)
        except (TypeError, ValueError):
            max_rows = 1000

        self.log.info("executing_sql_query", sql_length=len(sql), database=database)

        try:
            import pyodbc  # local import — keeps the rest of the module usable without ODBC
        except ImportError:
            return {"error": "pyodbc not installed; cannot reach SQL endpoint"}

        # Build the connection in a worker thread (pyodbc is sync).
        def _run() -> dict[str, Any]:
            import struct as _struct

            token = self.credential.get_token(SQL_TOKEN_RESOURCE).token
            token_bytes = token.encode("UTF-16-LE")
            token_struct = _struct.pack(
                f"=i{len(token_bytes)}s", len(token_bytes), token_bytes
            )
            conn_str = (
                "Driver={ODBC Driver 18 for SQL Server};"
                f"Server={server},1433;"
                f"Database={database};"
                "Encrypt=Yes;TrustServerCertificate=No;"
            )
            with pyodbc.connect(
                conn_str,
                attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct},
                timeout=30,
            ) as conn:
                cur = conn.cursor()
                cur.execute(sql)
                if cur.description is None:
                    # DDL or no resultset
                    return {"columns": [], "rows": [], "row_count": 0, "truncated": False}
                cols = [c[0] for c in cur.description]
                rows: list[list[Any]] = []
                for i, row in enumerate(cur):
                    if i >= max_rows:
                        return {
                            "columns": cols,
                            "rows": rows,
                            "row_count": len(rows),
                            "truncated": True,
                        }
                    rows.append([_coerce(v) for v in row])
                return {
                    "columns": cols,
                    "rows": rows,
                    "row_count": len(rows),
                    "truncated": False,
                }

        try:
            return await asyncio.to_thread(_run)
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}

    async def run_spark_sql(
        self,
        sql: str,
        lakehouse_id: str | None = None,
        max_rows: int = 100,
    ) -> dict[str, Any]:
        """Back-compat shim. Delegates to execute_sql_query (#55663).

        The legacy implementation POSTed to a Fabric REST endpoint that does
        not exist. Most agent queries are read-only SELECT / COUNT / joins
        which are identical in T-SQL and Spark SQL, so delegation works.
        """
        # lakehouse_id is ignored — SQL endpoint uses database name
        return await self.execute_sql_query(sql=sql, max_rows=max_rows)

    async def validate_table_exists(
        self,
        table_name: str,
        schema_name: str = "dbo",
        lakehouse_id: str | None = None,
    ) -> bool:
        """Check if a table exists in the lakehouse via OneLake DFS.

        Uses OneLake DFS GET filesystem (the same mechanism we already use
        for uploads) rather than the REST /tables endpoint, which fails with
        ``UnsupportedOperationForSchemasEnabledLakehouse`` on our lakehouses.

        Args:
            table_name: Table name
            schema_name: Schema name (typically dimension/fact/log)
            lakehouse_id: Lakehouse ID

        Returns:
            True if the table directory exists in OneLake.
        """
        lh_id = lakehouse_id or self.lakehouse_id
        if not lh_id:
            raise ValueError("Lakehouse ID not configured")
        url = (
            f"{ONELAKE_API_BASE}/{self.workspace_id}"
            f"?resource=filesystem&recursive=false"
            f"&directory={lh_id}/Tables/{schema_name}/{table_name}"
        )
        storage_token = self.credential.get_token("https://storage.azure.com/.default").token
        headers = {"Authorization": f"Bearer {storage_token}"}
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(url, headers=headers)
                if response.status_code == 404:
                    return False
                response.raise_for_status()
                # If we got here, the directory exists.
                return True
        except Exception:
            return False

    async def refresh_sql_endpoint_metadata(
        self, workspace_id: str | None = None
    ) -> bool:
        """Force the workspace's SQL analytics endpoint to sync lakehouse metadata.

        Freshly-written Delta tables can lag the SQL endpoint by minutes
        (observed live: >6 min); this preview API syncs on demand so row-count
        verification doesn't fail on a table that exists. Best-effort: returns
        False on any error rather than raising.
        """
        ws_id = workspace_id or self.workspace_id
        try:
            endpoints = await self.list_items(
                workspace_id=ws_id, item_type="SQLEndpoint"
            )
            if not endpoints:
                return False
            url = (
                f"{FABRIC_API_BASE}/workspaces/{ws_id}/sqlEndpoints/"
                f"{endpoints[0].id}/refreshMetadata?preview=true"
            )
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(url, headers=self._get_headers(), json={})
                self.log.info(
                    "sql_endpoint_metadata_refreshed",
                    workspace=ws_id,
                    status=response.status_code,
                )
                return response.status_code in (200, 202)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("sql_endpoint_refresh_failed", error=str(exc))
            return False

        # (Old implementation retained below for reference but unreachable.)
        try:
            await self.get_table_schema(table_name, schema_name, lakehouse_id)
            return True
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return False
            raise

    # =========================================================================
    # Workspace management — used by WorkspacePoolManager for agent pools
    # =========================================================================

    async def list_workspaces(self) -> list[WorkspaceInfo]:
        """List all workspaces the caller can see."""
        url = f"{FABRIC_API_BASE}/workspaces"
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(url, headers=self._get_headers())
            response.raise_for_status()
            return [
                WorkspaceInfo(
                    id=w["id"],
                    name=w["displayName"],
                    capacity_id=w.get("capacityId"),
                    description=w.get("description", ""),
                )
                for w in response.json().get("value", [])
            ]

    async def get_workspace_by_name(self, name: str) -> WorkspaceInfo | None:
        """Find a workspace by display name. Returns None if not found."""
        for ws in await self.list_workspaces():
            if ws.name == name:
                return ws
        return None

    async def create_workspace(
        self, name: str, capacity_id: str, description: str = ""
    ) -> WorkspaceInfo:
        """Create a new Fabric workspace and assign it to the given capacity."""
        url = f"{FABRIC_API_BASE}/workspaces"
        payload = {
            "displayName": name,
            "capacityId": capacity_id,
            "description": description,
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(url, headers=self._get_headers(), json=payload)
            response.raise_for_status()
            data = response.json()
            self.log.info("workspace_created", id=data["id"], name=name)
            return WorkspaceInfo(
                id=data["id"],
                name=data["displayName"],
                capacity_id=capacity_id,
                description=description,
            )

    async def delete_workspace(self, workspace_id: str) -> None:
        """Delete a workspace. Idempotent: returns silently on 404."""
        url = f"{FABRIC_API_BASE}/workspaces/{workspace_id}"
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.delete(url, headers=self._get_headers())
            if response.status_code == 404:
                return
            response.raise_for_status()
            self.log.info("workspace_deleted", id=workspace_id)

    async def assign_workspace_role(
        self, workspace_id: str, principal_id: str, role: str = "Member"
    ) -> None:
        """Grant a user/SPN/group a role on the workspace.

        Args:
            workspace_id: target workspace
            principal_id: object id of the user / SPN / security group
            role: one of Admin | Member | Contributor | Viewer
        """
        url = f"{FABRIC_API_BASE}/workspaces/{workspace_id}/roleAssignments"
        payload = {"principal": {"id": principal_id, "type": "User"}, "role": role}
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(url, headers=self._get_headers(), json=payload)
            response.raise_for_status()

    # =========================================================================
    # Item management — upload notebooks, lakehouses, semantic models
    # =========================================================================

    async def list_items(
        self, workspace_id: str | None = None, item_type: str | None = None
    ) -> list[ItemInfo]:
        """List items in a workspace. Optionally filter by type."""
        ws_id = workspace_id or self.workspace_id
        url = f"{FABRIC_API_BASE}/workspaces/{ws_id}/items"
        params = {"type": item_type} if item_type else {}
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(url, headers=self._get_headers(), params=params)
            response.raise_for_status()
            return [
                ItemInfo(id=it["id"], name=it["displayName"], type=it["type"], workspace_id=ws_id)
                for it in response.json().get("value", [])
            ]

    async def get_item_by_name(
        self, name: str, item_type: str, workspace_id: str | None = None
    ) -> ItemInfo | None:
        """Find an item by name within the workspace + type. Returns None if missing."""
        for it in await self.list_items(workspace_id=workspace_id, item_type=item_type):
            if it.name == name:
                return it
        return None

    async def upload_item(
        self,
        item_dir: Path,
        item_type: str,
        workspace_id: str | None = None,
    ) -> ItemInfo:
        """Upload a Fabric item directory (Notebook / Lakehouse / SemanticModel / ...).

        The Fabric item-definition API takes a list of `{path, payload, payloadType}` parts.
        We zip the directory's files into base64-encoded parts and POST them.

        Args:
            item_dir: local path to the item directory (e.g. platform/silver/silver-orchestrator.Notebook)
            item_type: Fabric item type ("Notebook", "Lakehouse", "SemanticModel", ...)
            workspace_id: target workspace (defaults to self.workspace_id)
        """
        ws_id = workspace_id or self.workspace_id
        if not item_dir.is_dir():
            raise ValueError(f"Item directory not found: {item_dir}")

        parts = []
        for f in sorted(item_dir.rglob("*")):
            if f.is_dir() or "__pycache__" in f.parts or f.name.startswith("."):
                continue
            rel = f.relative_to(item_dir).as_posix()
            payload_b64 = base64.b64encode(f.read_bytes()).decode("ascii")
            parts.append({"path": rel, "payload": payload_b64, "payloadType": "InlineBase64"})

        payload = {
            "displayName": item_dir.stem,
            "type": item_type,
            "definition": {"parts": parts},
        }
        url = f"{FABRIC_API_BASE}/workspaces/{ws_id}/items"
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(url, headers=self._get_headers(), json=payload)
            response.raise_for_status()
            if response.status_code == 202:
                location = response.headers.get("Location")
                if not location:
                    raise RuntimeError("Fabric item create returned 202 without a Location header")
                deadline = time.monotonic() + 300
                while True:
                    operation = await client.get(location, headers=self._get_headers())
                    operation.raise_for_status()
                    operation_data = operation.json()
                    status = str(operation_data.get("status", "")).lower()
                    if status == "succeeded":
                        break
                    if status in {"failed", "cancelled"}:
                        detail = operation_data.get("error") or operation_data
                        raise RuntimeError(f"Fabric item create {status}: {detail}")
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Fabric item create timed out: {item_dir.stem}")
                    retry_after = operation.headers.get("Retry-After", "2")
                    await asyncio.sleep(max(0.1, float(retry_after)))
                created = await self.get_item_by_name(item_dir.stem, item_type, ws_id)
                if created is None:
                    raise RuntimeError(
                        f"Fabric item create succeeded but item was not found: {item_dir.stem}"
                    )
                self.log.info("item_uploaded", name=item_dir.stem, type=item_type)
                return created
            data = response.json()
            self.log.info("item_uploaded", name=item_dir.stem, type=item_type)
            return ItemInfo(id=data["id"], name=data["displayName"], type=item_type, workspace_id=ws_id)

    async def upsert_item(
        self,
        item_dir: Path,
        item_type: str,
        workspace_id: str | None = None,
    ) -> ItemInfo:
        """Upload an item, replacing it if one with the same name already exists."""
        ws_id = workspace_id or self.workspace_id
        existing = await self.get_item_by_name(item_dir.stem, item_type, ws_id)
        if existing:
            await self.delete_item(existing.id, workspace_id=ws_id)
        return await self.upload_item(item_dir, item_type, workspace_id=ws_id)

    async def delete_item(self, item_id: str, workspace_id: str | None = None) -> None:
        """Delete a Fabric item. Idempotent: returns silently on 404."""
        ws_id = workspace_id or self.workspace_id
        url = f"{FABRIC_API_BASE}/workspaces/{ws_id}/items/{item_id}"
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.delete(url, headers=self._get_headers())
            if response.status_code == 404:
                return
            response.raise_for_status()

    # =========================================================================
    # Lakehouse Files — direct OneLake upload for YAMLs, libs.zip, etc.
    # =========================================================================

    async def upload_to_lakehouse_files(
        self,
        local_path: Path,
        remote_path: str,
        lakehouse_id: str | None = None,
        workspace_id: str | None = None,
    ) -> None:
        """Upload a local file to the lakehouse Files/ area via OneLake DFS API.

        Args:
            local_path: file on disk to upload
            remote_path: destination path under Files/ (e.g. "inputs/silver/customers.yaml")
            lakehouse_id: target lakehouse (defaults to self.lakehouse_id)
            workspace_id: target workspace (defaults to self.workspace_id)
        """
        if not local_path.is_file():
            raise ValueError(f"Local file not found: {local_path}")
        ws_id = workspace_id or self.workspace_id
        lh_id = lakehouse_id or self.lakehouse_id
        if not lh_id:
            raise ValueError("Lakehouse ID not configured")

        # OneLake URL pattern: /<workspaceId>/<lakehouseId>/Files/<remote_path>
        clean_remote = remote_path.lstrip("/")
        url = f"{ONELAKE_API_BASE}/{ws_id}/{lh_id}/Files/{clean_remote}"

        # OneLake uses the storage token, not the Fabric API token
        storage_token = self.credential.get_token("https://storage.azure.com/.default").token
        dfs_headers = {"Authorization": f"Bearer {storage_token}"}

        content = local_path.read_bytes()
        async with httpx.AsyncClient(timeout=120.0) as client:
            # DFS API: create empty file, then append data, then flush
            create = await client.put(url, headers=dfs_headers, params={"resource": "file"})
            create.raise_for_status()

            append_headers = {**dfs_headers, "Content-Type": "application/octet-stream"}
            append = await client.patch(
                url,
                headers=append_headers,
                params={"action": "append", "position": "0"},
                content=content,
            )
            append.raise_for_status()

            flush = await client.patch(
                url,
                headers=dfs_headers,
                params={"action": "flush", "position": str(len(content))},
            )
            flush.raise_for_status()

        self.log.info("file_uploaded", remote=clean_remote, bytes=len(content))

    async def upload_directory_to_lakehouse_files(
        self,
        local_dir: Path,
        remote_prefix: str = "",
        lakehouse_id: str | None = None,
        workspace_id: str | None = None,
    ) -> int:
        """Recursively upload a directory tree into the lakehouse Files/ area.

        Returns the number of files uploaded. Skips __pycache__ and dotfiles.
        """
        if not local_dir.is_dir():
            raise ValueError(f"Local directory not found: {local_dir}")
        count = 0
        for f in local_dir.rglob("*"):
            if f.is_dir() or "__pycache__" in f.parts or f.name.startswith("."):
                continue
            rel = f.relative_to(local_dir).as_posix()
            remote = f"{remote_prefix.rstrip('/')}/{rel}" if remote_prefix else rel
            await self.upload_to_lakehouse_files(f, remote, lakehouse_id, workspace_id)
            count += 1
        return count


# =============================================================================
# Tool Functions (for agent use)
# =============================================================================

_fabric_client: FabricClient | None = None


def _get_client() -> FabricClient:
    """Get or create the Fabric client singleton."""
    global _fabric_client
    if _fabric_client is None:
        _fabric_client = FabricClient()
    return _fabric_client


@tool(
    name="execute_notebook",
    description="""Execute a Microsoft Fabric notebook and wait for completion.
    Use this to run validation/test notebooks for pipeline testing.
    Pass parameters as JSON string: '{"table_name": "d_contact", "dry_run": true}'
    Returns run status, duration, and any output.""",
)
async def execute_notebook(
    notebook_id: str,
    parameters: str | None = None,
    timeout_seconds: int = 600,
) -> dict[str, Any]:
    """Execute a Fabric notebook."""
    import json

    client = _get_client()
    params = json.loads(parameters) if parameters else None
    result = await client.execute_notebook(
        notebook_id=notebook_id,
        parameters=params,
        timeout_seconds=timeout_seconds,
    )
    return result.to_dict()


@tool(
    name="get_notebook_output",
    description="""Get the output of a completed notebook run.
    Returns cell outputs, returned variables, and execution logs.""",
)
async def get_notebook_output(run_id: str) -> dict[str, Any]:
    """Get notebook run output."""
    client = _get_client()
    return await client.get_notebook_output(run_id)


@tool(
    name="list_lakehouse_tables",
    description="""List all tables in a Fabric lakehouse.
    Returns a list of {schema, name} entries.
    Falls back to the SQL endpoint when the REST API rejects the request
    (e.g. schema-enabled lakehouses where /lakehouses/{lh}/tables returns 400).""",
)
async def list_lakehouse_tables(lakehouse_id: str | None = None) -> dict[str, Any]:
    """List lakehouse tables. Resilient to REST 400 / 404 — falls back to SQL."""
    client = _get_client()
    try:
        rows = await client.list_lakehouse_tables(lakehouse_id)
        return {"tables": rows, "source": "rest"}
    except (httpx.HTTPStatusError, FileNotFoundError) as e:
        # Schema-enabled lakehouses reject /tables. Use INFORMATION_SCHEMA instead.
        sql = (
            "SELECT TABLE_SCHEMA AS [schema], TABLE_NAME AS [name] "
            "FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_TYPE = 'BASE TABLE' "
            "ORDER BY TABLE_SCHEMA, TABLE_NAME"
        )
        try:
            sql_result = await client.execute_sql_query(sql=sql, max_rows=5000)
        except Exception as inner:
            return {"tables": [], "source": "rest_then_sql_failed",
                    "error": f"REST: {e}; SQL fallback: {inner}"}
        rows = [
            {"schema": r[0], "name": r[1]}
            for r in (sql_result.get("rows") or [])
        ]
        return {"tables": rows, "source": "sql_endpoint"}


@tool(
    name="get_table_schema",
    description="""Get the schema of a lakehouse table.
    Returns column names and data types.
    Use to verify table structure matches YAML configuration.""",
)
async def get_table_schema(
    table_name: str,
    schema_name: str = "dbo",
    lakehouse_id: str | None = None,
) -> dict[str, Any]:
    """Get table schema. Returns a structured "not found" response on 404
    instead of raising — lets agents treat missing tables as a finding."""
    client = _get_client()
    try:
        result = await client.get_table_schema(table_name, schema_name, lakehouse_id)
        return result.to_dict()
    except FileNotFoundError as e:
        return {
            "exists": False,
            "name": f"{schema_name}.{table_name}",
            "columns": [],
            "error": str(e),
        }


@tool(
    name="execute_sql_query",
    description="""Run a T-SQL query against the Fabric SQL endpoint.
    Use this for data validation against lakehouse / warehouse tables:
    - SELECT COUNT(*) FROM <schema>.<table>          — row count checks
    - SELECT TOP N * FROM <schema>.<table>           — sample data
    - SELECT COUNT(DISTINCT col) FROM ...            — uniqueness
    - SELECT * FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME='...'
    - Joins across schemas to verify referential integrity
    Returns {columns, rows, row_count, truncated} or {error}.""",
)
async def execute_sql_query(
    sql: str,
    database: str | None = None,
    max_rows: int = 1000,
) -> dict[str, Any]:
    """Execute T-SQL via Fabric SQL endpoint."""
    client = _get_client()
    return await client.execute_sql_query(sql=sql, database=database, max_rows=max_rows)


@tool(
    name="run_spark_sql",
    description="""(Legacy name — prefer execute_sql_query.) Runs a SQL query
    against the lakehouse via the Fabric SQL endpoint. Same behaviour as
    execute_sql_query for SELECT/COUNT/joins.""",
)
async def run_spark_sql(
    sql: str,
    lakehouse_id: str | None = None,
    max_rows: int = 100,
) -> dict[str, Any]:
    """Delegate to execute_sql_query via the SQL endpoint."""
    client = _get_client()
    return await client.run_spark_sql(sql, lakehouse_id, max_rows)


@tool(
    name="validate_table_exists",
    description="""Check if a table exists in the lakehouse.
    Returns true/false. Use before running queries on potentially missing tables.""",
)
async def validate_table_exists(
    table_name: str,
    schema_name: str = "dbo",
    lakehouse_id: str | None = None,
) -> bool:
    """Check if table exists."""
    client = _get_client()
    return await client.validate_table_exists(table_name, schema_name, lakehouse_id)
