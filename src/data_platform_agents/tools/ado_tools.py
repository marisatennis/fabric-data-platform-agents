"""Azure DevOps integration tools for work item management.

This module provides tools for agents to interact with Azure DevOps:
- Create/update work items (User Stories, Bugs, Tasks)
- Query work items
- Link PRs to work items
- Add comments and attachments

Authentication uses PAT (Personal Access Token) from environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

import structlog
from azure.devops.connection import Connection
from azure.devops.v7_1.work_item_tracking import WorkItemTrackingClient
from azure.devops.v7_1.work_item_tracking.models import (
    JsonPatchOperation,
    Wiql,
    WorkItem,
)
from msrest.authentication import BasicAuthentication

from ..core.tools import Tool, ToolParameter, tool

logger = structlog.get_logger()


class WorkItemType(Enum):
    """Azure DevOps work item types."""

    USER_STORY = "User Story"
    BUG = "Bug"
    TASK = "Task"
    FEATURE = "Feature"
    EPIC = "Epic"


class WorkItemState(Enum):
    """Common work item states."""

    NEW = "New"
    ACTIVE = "Active"
    IN_PROGRESS = "In Progress"
    RESOLVED = "Resolved"
    CLOSED = "Closed"


@dataclass
class WorkItemData:
    """Data structure for work item information."""

    id: int
    title: str
    type: str
    state: str
    assigned_to: str | None = None
    description: str | None = None
    area_path: str | None = None
    iteration_path: str | None = None
    tags: list[str] = field(default_factory=list)
    url: str | None = None
    created_date: datetime | None = None
    changed_date: datetime | None = None
    parent_id: int | None = None

    @classmethod
    def from_work_item(cls, wi: WorkItem) -> "WorkItemData":
        """Create from Azure DevOps WorkItem object."""
        fields = wi.fields or {}
        return cls(
            id=wi.id,
            title=fields.get("System.Title", ""),
            type=fields.get("System.WorkItemType", ""),
            state=fields.get("System.State", ""),
            assigned_to=fields.get("System.AssignedTo", {}).get("displayName")
            if isinstance(fields.get("System.AssignedTo"), dict)
            else fields.get("System.AssignedTo"),
            description=fields.get("System.Description"),
            area_path=fields.get("System.AreaPath"),
            iteration_path=fields.get("System.IterationPath"),
            tags=fields.get("System.Tags", "").split("; ")
            if fields.get("System.Tags")
            else [],
            url=wi.url,
            created_date=fields.get("System.CreatedDate"),
            changed_date=fields.get("System.ChangedDate"),
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "id": self.id,
            "title": self.title,
            "type": self.type,
            "state": self.state,
            "assigned_to": self.assigned_to,
            "description": self.description,
            "area_path": self.area_path,
            "iteration_path": self.iteration_path,
            "tags": self.tags,
            "url": self.url,
        }


class ADOClient:
    """Client for Azure DevOps operations.

    Handles authentication and provides methods for work item management.
    Uses the azure-devops SDK under the hood.
    """

    def __init__(
        self,
        organization_url: str | None = None,
        project: str | None = None,
        pat: str | None = None,
    ):
        """Initialize ADO client.

        Args:
            organization_url: ADO organization URL (e.g., https://dev.azure.com/myorg)
            project: Project name
            pat: Personal Access Token (or set AZURE_DEVOPS_PAT env var)
        """
        self.organization_url = organization_url or os.environ.get("AZURE_DEVOPS_ORG_URL")
        self.project = project or os.environ.get("AZURE_DEVOPS_PROJECT")
        self.pat = pat or os.environ.get("AZURE_DEVOPS_PAT")

        if not all([self.organization_url, self.project, self.pat]):
            raise ValueError(
                "ADO configuration incomplete. Set AZURE_DEVOPS_ORG_URL, "
                "AZURE_DEVOPS_PROJECT, and AZURE_DEVOPS_PAT environment variables."
            )

        self.log = logger.bind(component="ado_client", project=self.project)
        self._connection: Connection | None = None
        self._wit_client: WorkItemTrackingClient | None = None

    @property
    def connection(self) -> Connection:
        """Get or create ADO connection."""
        if self._connection is None:
            credentials = BasicAuthentication("", self.pat)
            self._connection = Connection(
                base_url=self.organization_url, creds=credentials
            )
            self.log.info("connected_to_ado")
        return self._connection

    @property
    def wit_client(self) -> WorkItemTrackingClient:
        """Get Work Item Tracking client."""
        if self._wit_client is None:
            self._wit_client = self.connection.clients.get_work_item_tracking_client()
        return self._wit_client

    def create_work_item(
        self,
        title: str,
        work_item_type: str = "User Story",
        description: str | None = None,
        area_path: str | None = None,
        iteration_path: str | None = None,
        tags: list[str] | None = None,
        assigned_to: str | None = None,
        parent_id: int | None = None,
        custom_fields: dict[str, Any] | None = None,
    ) -> WorkItemData:
        """Create a new work item.

        Args:
            title: Work item title
            work_item_type: Type (User Story, Bug, Task, etc.)
            description: HTML description
            area_path: Area path (e.g., "Project\\Team")
            iteration_path: Iteration path (e.g., "Project\\Sprint 1")
            tags: List of tags
            assigned_to: Email or name of assignee
            parent_id: Parent work item ID for hierarchy
            custom_fields: Additional fields as {field_name: value}

        Returns:
            Created WorkItemData
        """
        self.log.info("creating_work_item", title=title, type=work_item_type)

        # Build patch document
        patch_document: list[JsonPatchOperation] = [
            JsonPatchOperation(
                op="add",
                path="/fields/System.Title",
                value=title,
            )
        ]

        if description:
            patch_document.append(
                JsonPatchOperation(
                    op="add",
                    path="/fields/System.Description",
                    value=description,
                )
            )

        if area_path:
            patch_document.append(
                JsonPatchOperation(
                    op="add",
                    path="/fields/System.AreaPath",
                    value=area_path,
                )
            )

        if iteration_path:
            patch_document.append(
                JsonPatchOperation(
                    op="add",
                    path="/fields/System.IterationPath",
                    value=iteration_path,
                )
            )

        if tags:
            patch_document.append(
                JsonPatchOperation(
                    op="add",
                    path="/fields/System.Tags",
                    value="; ".join(tags),
                )
            )

        if assigned_to:
            patch_document.append(
                JsonPatchOperation(
                    op="add",
                    path="/fields/System.AssignedTo",
                    value=assigned_to,
                )
            )

        # Add parent link if specified
        if parent_id:
            patch_document.append(
                JsonPatchOperation(
                    op="add",
                    path="/relations/-",
                    value={
                        "rel": "System.LinkTypes.Hierarchy-Reverse",
                        "url": f"{self.organization_url}/{self.project}/_apis/wit/workItems/{parent_id}",
                    },
                )
            )

        # Add custom fields
        if custom_fields:
            for field_name, value in custom_fields.items():
                patch_document.append(
                    JsonPatchOperation(
                        op="add",
                        path=f"/fields/{field_name}",
                        value=value,
                    )
                )

        work_item = self.wit_client.create_work_item(
            document=patch_document,
            project=self.project,
            type=work_item_type,
        )

        self.log.info("created_work_item", id=work_item.id)
        return WorkItemData.from_work_item(work_item)

    def get_work_item(self, work_item_id: int, expand: str = "All") -> WorkItemData:
        """Get a work item by ID.

        Args:
            work_item_id: Work item ID
            expand: Fields to expand (None, Relations, Fields, Links, All)

        Returns:
            WorkItemData
        """
        work_item = self.wit_client.get_work_item(
            id=work_item_id,
            project=self.project,
            expand=expand,
        )
        return WorkItemData.from_work_item(work_item)

    def update_work_item(
        self,
        work_item_id: int,
        title: str | None = None,
        state: str | None = None,
        description: str | None = None,
        assigned_to: str | None = None,
        tags: list[str] | None = None,
        custom_fields: dict[str, Any] | None = None,
    ) -> WorkItemData:
        """Update an existing work item.

        Args:
            work_item_id: ID of work item to update
            title: New title (optional)
            state: New state (optional)
            description: New description (optional)
            assigned_to: New assignee (optional)
            tags: New tags (replaces existing)
            custom_fields: Additional fields to update

        Returns:
            Updated WorkItemData
        """
        self.log.info("updating_work_item", id=work_item_id)

        patch_document: list[JsonPatchOperation] = []

        if title:
            patch_document.append(
                JsonPatchOperation(op="replace", path="/fields/System.Title", value=title)
            )

        if state:
            patch_document.append(
                JsonPatchOperation(op="replace", path="/fields/System.State", value=state)
            )

        if description:
            patch_document.append(
                JsonPatchOperation(
                    op="replace", path="/fields/System.Description", value=description
                )
            )

        if assigned_to:
            patch_document.append(
                JsonPatchOperation(
                    op="replace", path="/fields/System.AssignedTo", value=assigned_to
                )
            )

        if tags is not None:
            patch_document.append(
                JsonPatchOperation(
                    op="replace", path="/fields/System.Tags", value="; ".join(tags)
                )
            )

        if custom_fields:
            for field_name, value in custom_fields.items():
                patch_document.append(
                    JsonPatchOperation(op="replace", path=f"/fields/{field_name}", value=value)
                )

        work_item = self.wit_client.update_work_item(
            document=patch_document,
            id=work_item_id,
            project=self.project,
        )

        return WorkItemData.from_work_item(work_item)

    def add_comment(self, work_item_id: int, comment: str) -> dict[str, Any]:
        """Add a comment to a work item.

        Args:
            work_item_id: Work item ID
            comment: Comment text (supports HTML)

        Returns:
            Comment info
        """
        self.log.info("adding_comment", work_item_id=work_item_id)

        # Comments are added via the discussion field or the Comments API
        # Using the add_comment method from the client
        result = self.wit_client.add_comment(
            request={"text": comment},
            project=self.project,
            work_item_id=work_item_id,
        )

        return {
            "id": result.id,
            "text": result.text,
            "created_by": result.created_by.display_name if result.created_by else None,
            "created_date": str(result.created_date),
        }

    def query_work_items(self, wiql_query: str, top: int = 50) -> list[WorkItemData]:
        """Query work items using WIQL.

        Args:
            wiql_query: WIQL query string
            top: Maximum results to return

        Returns:
            List of WorkItemData
        """
        self.log.info("querying_work_items", top=top)

        wiql = Wiql(query=wiql_query)
        result = self.wit_client.query_by_wiql(wiql=wiql, project=self.project, top=top)

        if not result.work_items:
            return []

        # Fetch full work item details
        ids = [wi.id for wi in result.work_items]
        work_items = self.wit_client.get_work_items(
            ids=ids,
            project=self.project,
            expand="Fields",
        )

        return [WorkItemData.from_work_item(wi) for wi in work_items]

    def link_pr_to_work_item(
        self, work_item_id: int, pr_url: str, comment: str | None = None
    ) -> WorkItemData:
        """Link a pull request to a work item.

        Args:
            work_item_id: Work item ID
            pr_url: URL of the pull request
            comment: Optional comment to add

        Returns:
            Updated WorkItemData
        """
        self.log.info("linking_pr", work_item_id=work_item_id, pr_url=pr_url)

        patch_document = [
            JsonPatchOperation(
                op="add",
                path="/relations/-",
                value={
                    "rel": "ArtifactLink",
                    "url": pr_url,
                    "attributes": {
                        "name": "Pull Request",
                        "comment": comment or "Linked by automation",
                    },
                },
            )
        ]

        work_item = self.wit_client.update_work_item(
            document=patch_document,
            id=work_item_id,
            project=self.project,
        )

        return WorkItemData.from_work_item(work_item)

    def create_child_task(
        self,
        parent_id: int,
        title: str,
        description: str | None = None,
        assigned_to: str | None = None,
    ) -> WorkItemData:
        """Create a child task under a parent work item.

        Args:
            parent_id: Parent work item ID
            title: Task title
            description: Task description
            assigned_to: Assignee

        Returns:
            Created task WorkItemData
        """
        return self.create_work_item(
            title=title,
            work_item_type="Task",
            description=description,
            assigned_to=assigned_to,
            parent_id=parent_id,
        )


# =============================================================================
# Tool Functions (for agent use)
# =============================================================================

# Singleton client (initialized on first use)
_ado_client: ADOClient | None = None


def _get_client() -> ADOClient:
    """Get or create the ADO client singleton."""
    global _ado_client
    if _ado_client is None:
        _ado_client = ADOClient()
    return _ado_client


@tool(
    name="create_work_item",
    description="""Create a new Azure DevOps work item (User Story, Bug, or Task).
    Use this to track new table implementations, bug fixes, or feature requests.
    Returns the created work item ID and URL.""",
)
def create_work_item(
    title: str,
    work_item_type: str = "User Story",
    description: str | None = None,
    tags: str | None = None,
    assigned_to: str | None = None,
    parent_id: int | None = None,
) -> dict[str, Any]:
    """Create a work item in Azure DevOps."""
    client = _get_client()
    tag_list = tags.split(",") if tags else None
    result = client.create_work_item(
        title=title,
        work_item_type=work_item_type,
        description=description,
        tags=tag_list,
        assigned_to=assigned_to,
        parent_id=parent_id,
    )
    return result.to_dict()


@tool(
    name="get_work_item",
    description="""Get details of an Azure DevOps work item by ID.
    Returns title, state, description, assignee, and other fields.""",
)
def get_work_item(work_item_id: int) -> dict[str, Any]:
    """Get a work item by ID."""
    client = _get_client()
    result = client.get_work_item(work_item_id)
    return result.to_dict()


@tool(
    name="update_work_item",
    description="""Update an existing Azure DevOps work item.
    Can update state, title, description, assignee, or tags.
    Use state='Resolved' when implementation is complete.""",
)
def update_work_item(
    work_item_id: int,
    state: str | None = None,
    title: str | None = None,
    description: str | None = None,
    assigned_to: str | None = None,
    tags: str | None = None,
) -> dict[str, Any]:
    """Update a work item."""
    client = _get_client()
    tag_list = tags.split(",") if tags else None
    result = client.update_work_item(
        work_item_id=work_item_id,
        state=state,
        title=title,
        description=description,
        assigned_to=assigned_to,
        tags=tag_list,
    )
    return result.to_dict()


@tool(
    name="query_work_items",
    description="""Query Azure DevOps work items using WIQL.
    Examples:
    - Find open items: "SELECT [Id] FROM WorkItems WHERE [State] = 'Active'"
    - Find by tag: "SELECT [Id] FROM WorkItems WHERE [Tags] CONTAINS 'data-platform'"
    - Find my items: "SELECT [Id] FROM WorkItems WHERE [Assigned To] = @Me"
    Returns list of work items matching the query.""",
)
def query_work_items(query: str, max_results: int = 50) -> list[dict[str, Any]]:
    """Query work items using WIQL."""
    client = _get_client()
    results = client.query_work_items(query, top=max_results)
    return [r.to_dict() for r in results]


@tool(
    name="add_work_item_comment",
    description="""Add a comment to an Azure DevOps work item.
    Use to provide progress updates, report errors, or document decisions.""",
)
def add_work_item_comment(work_item_id: int, comment: str) -> dict[str, Any]:
    """Add a comment to a work item."""
    client = _get_client()
    return client.add_comment(work_item_id, comment)


@tool(
    name="link_pr_to_work_item",
    description="""Link a pull request URL to an Azure DevOps work item.
    Creates an artifact link between the PR and the work item for traceability.""",
)
def link_pr_to_work_item(
    work_item_id: int, pr_url: str, comment: str | None = None
) -> dict[str, Any]:
    """Link a PR to a work item."""
    client = _get_client()
    result = client.link_pr_to_work_item(work_item_id, pr_url, comment)
    return result.to_dict()
