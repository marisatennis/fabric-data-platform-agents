"""Microsoft Fabric integration tools for notebook execution and testing.

This module provides tools for agents to interact with Microsoft Fabric:
- Execute notebooks (for pipeline validation)
- Get notebook execution results
- Query lakehouse tables (schema, data samples)
- Run Spark SQL for testing

Authentication uses Azure AD / service principal credentials.
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

import httpx
import structlog
from azure.identity import DefaultAzureCredential

from ..core.tools import tool

logger = structlog.get_logger()

# Fabric API base URL
FABRIC_API_BASE = "https://api.fabric.microsoft.com/v1"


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
    ) -> NotebookRunResult:
        """Execute a notebook and wait for completion.

        Args:
            notebook_id: ID of the notebook to execute
            parameters: Parameters to pass to the notebook
            timeout_seconds: Maximum time to wait for completion
            poll_interval_seconds: Interval between status checks

        Returns:
            NotebookRunResult with status and output
        """
        self.log.info("executing_notebook", notebook_id=notebook_id)

        # Start the notebook run
        run_id = await self._start_notebook_run(notebook_id, parameters)
        self.log.info("notebook_run_started", run_id=run_id)

        # Poll for completion
        start_time = time.time()
        while True:
            result = await self._get_notebook_run_status(run_id)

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
    ) -> str:
        """Start a notebook run.

        Uses the Fabric Items API to run a notebook.

        Args:
            notebook_id: Notebook item ID
            parameters: Notebook parameters

        Returns:
            Run ID
        """
        url = f"{FABRIC_API_BASE}/workspaces/{self.workspace_id}/items/{notebook_id}/jobs/instances"

        payload: dict[str, Any] = {"executionData": {}}
        if parameters:
            payload["executionData"]["parameters"] = parameters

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

    async def _get_notebook_run_status(self, run_id: str) -> NotebookRunResult:
        """Get the status of a notebook run.

        Args:
            run_id: Run ID from execute_notebook

        Returns:
            NotebookRunResult with current status
        """
        # Use the Job Scheduler API to get run status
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
        """Get schema information for a lakehouse table.

        Args:
            table_name: Name of the table
            schema_name: Schema name (default: dbo)
            lakehouse_id: Lakehouse ID (uses default if not provided)

        Returns:
            TableSchema with column information
        """
        lh_id = lakehouse_id or self.lakehouse_id
        if not lh_id:
            raise ValueError("Lakehouse ID not configured")

        url = (
            f"{FABRIC_API_BASE}/workspaces/{self.workspace_id}"
            f"/lakehouses/{lh_id}/tables/{schema_name}.{table_name}"
        )

        async with httpx.AsyncClient() as client:
            response = await client.get(url, headers=self._get_headers())
            response.raise_for_status()
            data = response.json()

            columns = [
                {"name": col["name"], "type": col["dataType"]}
                for col in data.get("columns", [])
            ]

            return TableSchema(
                name=f"{schema_name}.{table_name}",
                columns=columns,
                row_count=data.get("rowCount"),
            )

    async def run_spark_sql(
        self,
        sql: str,
        lakehouse_id: str | None = None,
        max_rows: int = 100,
    ) -> dict[str, Any]:
        """Run a Spark SQL query against a lakehouse.

        Note: This requires a running Spark session. For testing purposes,
        this method creates a notebook with the SQL and executes it.

        Args:
            sql: SQL query to execute
            lakehouse_id: Lakehouse ID
            max_rows: Maximum rows to return

        Returns:
            Query result with columns and rows
        """
        self.log.info("running_spark_sql", sql_length=len(sql))

        # For now, we'll use the SQL Analytics endpoint if available
        # This is a simplified implementation - full implementation would
        # create a temporary notebook or use Livy
        lh_id = lakehouse_id or self.lakehouse_id
        if not lh_id:
            raise ValueError("Lakehouse ID not configured")

        # Use the SQL endpoint for read queries
        url = (
            f"{FABRIC_API_BASE}/workspaces/{self.workspace_id}"
            f"/lakehouses/{lh_id}/queries"
        )

        payload = {"query": sql, "maxRows": max_rows}

        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(url, headers=self._get_headers(), json=payload)

            if response.status_code == 400:
                return {"error": "Query failed", "details": response.text}

            response.raise_for_status()
            return response.json()

    async def validate_table_exists(
        self,
        table_name: str,
        schema_name: str = "dbo",
        lakehouse_id: str | None = None,
    ) -> bool:
        """Check if a table exists in the lakehouse.

        Args:
            table_name: Table name
            schema_name: Schema name
            lakehouse_id: Lakehouse ID

        Returns:
            True if table exists
        """
        try:
            await self.get_table_schema(table_name, schema_name, lakehouse_id)
            return True
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return False
            raise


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
    Returns table names, schemas, and row counts.
    Use to verify table creation or find existing tables.""",
)
async def list_lakehouse_tables(lakehouse_id: str | None = None) -> list[dict[str, Any]]:
    """List lakehouse tables."""
    client = _get_client()
    return await client.list_lakehouse_tables(lakehouse_id)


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
    """Get table schema."""
    client = _get_client()
    result = await client.get_table_schema(table_name, schema_name, lakehouse_id)
    return result.to_dict()


@tool(
    name="run_spark_sql",
    description="""Run a Spark SQL query against the lakehouse.
    Use for data validation queries like:
    - COUNT(*) for row counts
    - SELECT DISTINCT for value checks
    - Schema queries (DESCRIBE TABLE)
    Returns query results as rows and columns.""",
)
async def run_spark_sql(
    sql: str,
    lakehouse_id: str | None = None,
    max_rows: int = 100,
) -> dict[str, Any]:
    """Run Spark SQL query."""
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
