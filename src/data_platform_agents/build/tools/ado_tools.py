"""Azure DevOps integration tools.

This module provides tools for agents to interact with Azure DevOps across
three surfaces:
  - Work items: create, query, comment, link
  - Git repos:  create branch, commit files, open PR, link PR <-> ticket
  - Pipelines: trigger by name, poll status, fetch logs

Authentication uses PAT (Personal Access Token) from environment.
"""

from __future__ import annotations

import base64
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

import structlog
from azure.devops.connection import Connection
from azure.devops.v7_1.git import GitClient
from azure.devops.v7_1.git.models import (
    Comment,
    GitCommitRef,
    GitPullRequest,
    GitPullRequestCommentThread,
    GitPush,
    GitRefUpdate,
)
from azure.devops.v7_1.pipelines import PipelinesClient
from azure.devops.v7_1.pipelines.models import RunPipelineParameters
from azure.devops.v7_1.work_item_tracking import WorkItemTrackingClient
from azure.devops.v7_1.work_item_tracking.models import (
    JsonPatchOperation,
    Wiql,
    WorkItem,
)
from msrest.authentication import BasicAuthentication, BasicTokenAuthentication

from ...core.tools import Tool, ToolParameter, tool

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

        # PAT is optional now: if it's absent we fall back to an AAD token via
        # DefaultAzureCredential (#55790). Only org_url + project are mandatory.
        if not all([self.organization_url, self.project]):
            raise ValueError(
                "ADO configuration incomplete. Set AZURE_DEVOPS_ORG_URL and "
                "AZURE_DEVOPS_PROJECT (AZURE_DEVOPS_PAT optional — AAD used if absent)."
            )

        self.log = logger.bind(component="ado_client", project=self.project)
        self._connection: Connection | None = None
        self._wit_client: WorkItemTrackingClient | None = None

    @property
    def connection(self) -> Connection:
        """Get or create ADO connection."""
        if self._connection is None:
            if self.pat:
                credentials = BasicAuthentication("", self.pat)
                self.log.info("connecting_to_ado", auth="pat")
            else:
                # AAD fallback (#55790): mint a token for the ADO resource and
                # use Bearer auth. Resource GUID is the Azure DevOps app ID.
                from azure.identity import DefaultAzureCredential

                token = DefaultAzureCredential().get_token(
                    "499b84ac-1321-427f-aa17-267ca6975798/.default"
                ).token
                credentials = BasicTokenAuthentication({"access_token": token})
                self.log.info("connecting_to_ado", auth="aad")
            self._connection = Connection(
                base_url=self.organization_url, creds=credentials
            )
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

        try:
            work_item = self.wit_client.update_work_item(
                document=patch_document,
                id=work_item_id,
                project=self.project,
            )
        except Exception as exc:
            # State names differ per process template (e.g. this project has
            # no 'In Progress' state). A rejected state must not kill the whole
            # update — retry without the state op and keep the rest.
            if state and "State" in str(exc):
                self.log.warning(
                    "work_item_state_rejected",
                    id=work_item_id,
                    state=state,
                    error=str(exc)[:200],
                )
                patch_document = [
                    op for op in patch_document
                    if op.path != "/fields/System.State"
                ]
                if not patch_document:
                    return self.get_work_item(work_item_id)
                work_item = self.wit_client.update_work_item(
                    document=patch_document,
                    id=work_item_id,
                    project=self.project,
                )
            else:
                raise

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

        # ADO comments render as HTML — markdown (## headers, - bullets,
        # - [x] checkboxes, ```code```) shows up as raw text. Agents author
        # comments in markdown, so convert to HTML here. If the text already
        # looks like HTML (has tags) we leave it alone.
        text = comment
        if "<" not in comment or ">" not in comment:
            try:
                import mistune

                text = mistune.html(comment)
            except Exception:
                # Fallback: at least preserve line breaks.
                text = comment.replace("\n", "<br>")

        result = self.wit_client.add_comment(
            request={"text": text},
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

    # =========================================================================
    # Linked artefact helpers — read mapping files attached to or linked from
    # tickets so MappingParser doesn't have to re-implement ADO traversal.
    # =========================================================================

    def get_linked_mapping_paths(self, work_item_id: int) -> list[str]:
        """Return repo-relative paths of mapping files linked from a work item.

        Looks at three places:
          1. System.Description -- regex out any `design/mapping/.../*.MD` paths
          2. Hyperlink-typed relations whose URL points into the repo
          3. Attached files named like `*.md` (less common)

        Returns repo-relative paths (e.g. `design/mapping/gold/dimension/d_contact.MD`)
        de-duplicated.
        """
        import re

        wi = self.wit_client.get_work_item(id=work_item_id, project=self.project, expand="Relations")
        paths: set[str] = set()

        desc = (wi.fields or {}).get("System.Description", "") or ""
        # match any "design/mapping/.../<name>.<md|MD>" anywhere in the description
        for m in re.finditer(r"(design/mapping/[\w/.\-]+?\.(?:md|MD))", desc):
            paths.add(m.group(1))

        for rel in (wi.relations or []):
            url = getattr(rel, "url", "") or ""
            if "design/mapping/" in url and url.lower().endswith((".md", ".md")):
                m = re.search(r"design/mapping/[\w/.\-]+?\.(?:md|MD)", url)
                if m:
                    paths.add(m.group(0))

        return sorted(paths)

    # =========================================================================
    # Git repos — branches, commits, pull requests
    # =========================================================================

    @property
    def git_client(self) -> GitClient:
        """Get the Git client."""
        if not hasattr(self, "_git_client") or self._git_client is None:
            self._git_client = self.connection.clients.get_git_client()
        return self._git_client

    def get_repository_id(self, repo_name: str) -> str:
        """Resolve a repo name to its repository GUID."""
        for r in self.git_client.get_repositories(project=self.project):
            if r.name == repo_name:
                return r.id
        raise ValueError(f"Repository not found in project {self.project}: {repo_name}")

    def get_branch_head(self, repo_id: str, branch: str) -> str:
        """Return the commit SHA at the head of the given branch."""
        ref_name = f"refs/heads/{branch}"
        refs = self.git_client.get_refs(repository_id=repo_id, project=self.project, filter=f"heads/{branch}")
        for r in refs:
            if r.name == ref_name:
                return r.object_id
        raise ValueError(f"Branch not found: {branch}")

    def create_branch(self, repo_id: str, new_branch: str, from_branch: str = "main") -> str:
        """Create a new branch from another branch's head. Returns the new commit SHA."""
        head_sha = self.get_branch_head(repo_id, from_branch)
        update = GitRefUpdate(
            name=f"refs/heads/{new_branch}",
            old_object_id="0000000000000000000000000000000000000000",
            new_object_id=head_sha,
        )
        result = self.git_client.update_refs(ref_updates=[update], repository_id=repo_id, project=self.project)
        if not result or not result[0].success:
            msg = result[0].custom_message if result else "unknown error"
            raise RuntimeError(f"Failed to create branch {new_branch}: {msg}")
        self.log.info("branch_created", branch=new_branch, base=from_branch)
        return head_sha

    def commit_files(
        self,
        repo_id: str,
        branch: str,
        files: dict[str, bytes],  # repo-relative path -> file contents
        message: str,
        author_email: str | None = None,
        author_name: str | None = None,
    ) -> str:
        """Commit one or more files to a branch via the Pushes API.

        Args:
            repo_id: repository GUID
            branch: target branch (must already exist)
            files: mapping of repo-relative path -> file bytes; pass `b""` to delete
            message: commit message
            author_email / author_name: override the author metadata

        Returns the new commit SHA.
        """
        head_sha = self.get_branch_head(repo_id, branch)

        existing_paths: set[str] = set()
        for path in files:
            try:
                self.git_client.get_item(
                    repository_id=repo_id,
                    project=self.project,
                    path=path,
                    version_descriptor={"version": branch, "versionType": "branch"},
                )
                existing_paths.add(path)
            except Exception:
                pass

        # The SDK accepts changes as plain dicts; serializes to the REST shape.
        changes: list[dict[str, Any]] = []
        for path, content in files.items():
            if content == b"":
                changes.append({"changeType": "delete", "item": {"path": path}})
                continue
            change_type = "edit" if path in existing_paths else "add"
            changes.append(
                {
                    "changeType": change_type,
                    "item": {"path": path},
                    "newContent": {
                        "content": base64.b64encode(content).decode("ascii"),
                        "contentType": "base64encoded",
                    },
                }
            )

        commit = GitCommitRef(comment=message, changes=changes)
        if author_email or author_name:
            commit.author = {"email": author_email, "name": author_name, "date": datetime.now(timezone.utc).isoformat()}

        push = GitPush(
            ref_updates=[GitRefUpdate(name=f"refs/heads/{branch}", old_object_id=head_sha)],
            commits=[commit],
        )
        result = self.git_client.create_push(push=push, repository_id=repo_id, project=self.project)
        new_sha = result.commits[0].commit_id
        self.log.info("commit_pushed", branch=branch, sha=new_sha[:8], files=len(files))
        return new_sha

    def open_pull_request(
        self,
        repo_id: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str = "",
        work_item_ids: list[int] | None = None,
        auto_complete_with: str | None = None,
    ) -> int:
        """Open a PR. Returns the pull request ID.

        Args:
            auto_complete_with: if set, enable auto-complete with this object id
                (typically the agent SPN's object id). PR will auto-merge once
                policies pass.
        """
        pr = GitPullRequest(
            source_ref_name=f"refs/heads/{source_branch}",
            target_ref_name=f"refs/heads/{target_branch}",
            title=title,
            description=description,
            work_item_refs=[{"id": str(w)} for w in (work_item_ids or [])],
        )
        created = self.git_client.create_pull_request(
            git_pull_request_to_create=pr, repository_id=repo_id, project=self.project
        )
        self.log.info("pr_opened", id=created.pull_request_id, title=title)

        if auto_complete_with:
            update = GitPullRequest(
                auto_complete_set_by={"id": auto_complete_with},
                completion_options={"deleteSourceBranch": True, "mergeStrategy": "squash"},
            )
            self.git_client.update_pull_request(
                git_pull_request_to_update=update,
                repository_id=repo_id,
                pull_request_id=created.pull_request_id,
                project=self.project,
            )

        return created.pull_request_id

    def comment_on_pull_request(self, repo_id: str, pull_request_id: int, content: str) -> None:
        """Add a single-line comment thread to a PR."""
        thread = GitPullRequestCommentThread(comments=[Comment(content=content, comment_type="text")])
        self.git_client.create_thread(
            comment_thread=thread,
            repository_id=repo_id,
            pull_request_id=pull_request_id,
            project=self.project,
        )

    # =========================================================================
    # Pipelines — trigger CI/CD by name, poll, fetch logs
    # =========================================================================

    @property
    def pipelines_client(self) -> PipelinesClient:
        """Get the Pipelines client."""
        if not hasattr(self, "_pipelines_client") or self._pipelines_client is None:
            self._pipelines_client = self.connection.clients.get_pipelines_client()
        return self._pipelines_client

    def get_pipeline_id(self, pipeline_name: str) -> int:
        """Resolve a pipeline (YAML name in Azure Pipelines) to its numeric ID."""
        for p in self.pipelines_client.list_pipelines(project=self.project):
            if p.name == pipeline_name:
                return p.id
        raise ValueError(f"Pipeline not found in project {self.project}: {pipeline_name}")

    def run_pipeline(
        self,
        pipeline_name: str,
        branch: str = "main",
        template_parameters: dict[str, Any] | None = None,
        variables: dict[str, Any] | None = None,
    ) -> int:
        """Trigger a pipeline run. Returns the run ID."""
        pipeline_id = self.get_pipeline_id(pipeline_name)
        params = RunPipelineParameters(
            resources={"repositories": {"self": {"refName": f"refs/heads/{branch}"}}},
            template_parameters=template_parameters or {},
            variables={k: {"value": str(v)} for k, v in (variables or {}).items()},
        )
        run = self.pipelines_client.run_pipeline(
            run_parameters=params, project=self.project, pipeline_id=pipeline_id
        )
        self.log.info("pipeline_run_started", pipeline=pipeline_name, run_id=run.id)
        return run.id

    def get_pipeline_run(self, pipeline_name: str, run_id: int) -> dict[str, Any]:
        """Get current state of a pipeline run."""
        pipeline_id = self.get_pipeline_id(pipeline_name)
        run = self.pipelines_client.get_run(project=self.project, pipeline_id=pipeline_id, run_id=run_id)
        return {
            "id": run.id,
            "state": run.state,        # "inProgress" | "completed" | "canceling"
            "result": run.result,      # "succeeded" | "failed" | "canceled" | None
            "created_date": run.created_date,
            "finished_date": run.finished_date,
        }

    def wait_for_pipeline_run(
        self,
        pipeline_name: str,
        run_id: int,
        timeout_seconds: int = 1800,
        poll_interval_seconds: int = 15,
    ) -> dict[str, Any]:
        """Poll until the pipeline run finishes or the timeout elapses."""
        start = time.time()
        while True:
            info = self.get_pipeline_run(pipeline_name, run_id)
            if info["state"] == "completed":
                return info
            if time.time() - start > timeout_seconds:
                info["result"] = "timeout"
                return info
            time.sleep(poll_interval_seconds)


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
