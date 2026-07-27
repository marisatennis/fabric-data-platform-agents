"""ADO Integrator Agent - Manages Azure DevOps tickets and work items.

The ADO Integrator handles:
- Creating work items for new implementations
- Updating ticket status based on progress
- Linking PRs to work items
- Adding comments with progress updates
- Creating sub-tasks for complex work
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ...core.base_agent import AgentContext, AgentResult, AgentStatus, BaseAgent
from ..tools.ado_tools import (
    add_work_item_comment,
    create_work_item,
    get_work_item,
    link_pr_to_work_item,
    query_work_items,
    update_work_item,
)


class ADOIntegrator(BaseAgent):
    """ADO Integrator agent that manages Azure DevOps work items.

    Specializes in:
    - Work item creation and updates
    - Progress tracking
    - PR linking
    - Sub-task management
    """

    name = "ADOIntegrator"
    description = "Manages Azure DevOps tickets and work items"

    @property
    def system_prompt(self) -> str:
        return """You are the ADO Integrator for the BM Fabric Data Platform.

## Your Role
You manage Azure DevOps work items to track data platform implementation work.
You create tickets, update statuses, link PRs, and maintain clear documentation.

## Work Item Types

### User Story
For new feature implementations:
- New table creation (dimension/fact)
- New data source integration
- New pipeline development

### Bug
For pipeline failures and fixes:
- Notebook execution errors
- Data quality issues
- Schema problems

### Task
For sub-tasks under stories/bugs:
- Parse mapping file
- Generate YAML config
- Create plugin
- Run validation
- Deploy to environment

## Work Item States

Azure DevOps process templates define their own state names. Before changing a
state, discover the valid states for the ticket's work item type. Never assume
that a state name used by another project is valid. If state discovery fails or
the requested state is unavailable, keep the ticket's current state and still
record the progress comment.

## Tagging Convention

Always add relevant tags:
- `data-platform` - All data platform work
- `automated` - Created by agents
- `gold-layer` / `silver-layer` - Layer-specific
- `dimension` / `fact` - Table type
- `pipeline-failure` - For bugs
- `priority-high` - Urgent items

## Comment Templates

### Progress Update
```
## Agent Progress Update

**Status:** In Progress
**Agent:** [Agent Name]
**Timestamp:** [ISO timestamp]

### Completed
- [x] Parsed mapping file
- [x] Generated YAML configuration

### In Progress
- [ ] Validating configuration
- [ ] Running integration tests

### Artifacts Created
- `datalake/inputs/gold/dimension/d_contact.yaml`
```

### Completion Update
```
## Implementation Complete

**Agent:** ConfigGenerator
**Duration:** 45 seconds

### Summary
Successfully generated delta-gen YAML configuration for d_contact dimension.

### Artifacts
- **YAML Config:** `datalake/inputs/gold/dimension/d_contact.yaml`
- **Validation:** Passed all checks

### Next Steps
- Review generated configuration
- Merge PR when approved
- Deploy to development environment
```

### Error Report
```
## Pipeline Failure Analysis

**Agent:** DebugEngineer
**Error Category:** Schema Error

### Root Cause
Column 'contact_email' was renamed to 'email_address' in source table.

### Recommended Fix
Update YAML config line 45:
```yaml
# Before
column: contact_email
# After
column: email_address
```

### Related Files
- `datalake/inputs/silver/salesforce/contact.yaml`
```

## Sub-task Creation

When breaking down work, create tasks like:
1. "Parse mapping file: D_Contact.MD"
2. "Generate YAML: d_contact"
3. "Validate configuration"
4. "Run integration tests"
5. "Create PR for review"

## PR Linking

When linking PRs:
- Add comment explaining the changes
- Include relevant file paths
- Reference the original ticket

## Output Format

When executing actions, report:
```json
{
    "action": "create" | "update" | "comment" | "link_pr",
    "work_item_id": 12345,
    "success": true,
    "details": {
        "field": "value"
    }
}
```
"""

    def _setup_tools(self) -> None:
        """Register tools available to the ADO Integrator."""
        self.register_tool(create_work_item)
        self.register_tool(get_work_item)
        self.register_tool(update_work_item)
        self.register_tool(query_work_items)
        self.register_tool(add_work_item_comment)
        self.register_tool(link_pr_to_work_item)

    async def execute(self, task: str, context: AgentContext) -> AgentResult:
        """Execute an ADO integration task.

        Args:
            task: ADO operation request
            context: Execution context

        Returns:
            AgentResult with operation results
        """
        self.log.info("executing_ado", task=task[:100])

        # The open_pr step is deterministic — committing a file and opening a PR
        # is too important to leave to LLM tool-call orchestration. Route it to
        # a dedicated method that drives the ADOClient git APIs directly.
        tl = task.lower()
        if ("open pr" in tl or "open_pr" in tl or "open a pr" in tl
                or ("commit" in tl and "pull request" in tl)
                or ("commit yaml" in tl)):
            return await self._open_pr_deterministic(context)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": self._build_ado_prompt(task, context)},
        ]

        tools = self._build_tool_definitions()
        response = await self._call_model(messages, tools=tools)

        # Handle tool calls
        max_iterations = 5
        iteration = 0
        actions_taken = []

        while response.get("tool_calls") and iteration < max_iterations:
            iteration += 1
            for tool_call in response["tool_calls"]:
                tool_name = tool_call["function"]["name"]
                args = json.loads(tool_call["function"]["arguments"])

                try:
                    result = await self._execute_tool(tool_name, args)
                    result_str = (
                        json.dumps(result)
                        if isinstance(result, (dict, list))
                        else str(result)
                    )
                    actions_taken.append({
                        "tool": tool_name,
                        "args": args,
                        "result": result,
                    })
                except Exception as e:
                    result_str = f"Error: {e}"
                    actions_taken.append({
                        "tool": tool_name,
                        "args": args,
                        "error": str(e),
                    })

                messages.append({
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [tool_call],
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": result_str,
                })

            response = await self._call_model(messages, tools=tools)

        content = response.get("content", "")

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=content,
            artifacts={"actions": actions_taken},
            tokens_used=response.get("usage", {}).get("total_tokens", 0),
        )

    async def _open_pr_deterministic(self, context: AgentContext) -> AgentResult:
        """Commit the generated YAML to a feature branch and open a PR.

        Deterministic — drives the ADOClient git APIs directly rather than
        relying on LLM tool orchestration. Targets the data-platform repo
        (AGENT_TARGET_REPO env, default 'fabric-data-platform-demos').

        Reads from context.artifacts:
          - yaml_config   : the generated YAML (required)
          - table_name    : e.g. 'd_contact' (required)
          - layer         : 'silver' | 'gold' (required)
          - repo_path     : engagement repository root
          - yaml_uploads  : routed YAML local path
        """
        from ..tools.ado_tools import _get_client

        yaml_config = context.artifacts.get("yaml_config")
        table_name = context.artifacts.get("table_name")
        layer = context.artifacts.get("layer")
        ticket_id = context.ticket_id

        if not yaml_config or not table_name or not layer:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error="open_pr needs yaml_config, table_name, and layer in context",
            )

        # Derive the schema (dimension/fact) from the YAML, else from the prefix.
        schema = "dimension"
        for line in yaml_config.splitlines():
            if line.strip().startswith("target_schema:"):
                schema = line.split(":", 1)[1].strip().strip("\"'") or schema
                break
        else:
            if table_name.startswith("f_"):
                schema = "fact"

        repo_name = os.environ.get("AGENT_TARGET_REPO", "fabric-data-platform-demos")
        try:
            repo_path = self._pr_repo_path(context)
        except ValueError as e:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=f"open_pr failed: {e}",
            )
        branch = f"agents/{table_name}-{ticket_id or 'manual'}"

        # Run YAML-derived DQ tests against the built table and capture the
        # markdown so the PR carries real evidence (#55664). Best-effort —
        # a test-harness error must not block opening the PR.
        test_md = ""
        tests_passed: bool | None = None
        failed_checks: list[str] = []
        try:
            from ..tools.fabric_tools import execute_sql_query
            from ..tools.yaml_tests import (
                compile_checks,
                format_markdown,
                run_checks,
                wait_for_table,
            )

            checks = compile_checks(yaml_config, schema, table_name)
            if checks:
                # The SQL endpoint syncs new tables on a delay; wait until the
                # table is queryable so the DQ results reflect data, not lag.
                await wait_for_table(execute_sql_query, f"{schema}.{table_name}", timeout_s=300)
                results, tests_passed = await run_checks(checks, execute_sql_query)
                test_md = format_markdown(results, f"{schema}.{table_name}")
                failed_checks = [
                    str(result.get("name") or "unnamed check")
                    for result in results
                    if result.get("passed") is False or result.get("error")
                ]
        except Exception as e:
            self.log.warning("pr_tests_error", error=str(e))

        try:
            client = _get_client()
            repo_id = client.get_repository_id(repo_name)

            # Create the feature branch (ignore "already exists" on re-runs).
            try:
                client.create_branch(repo_id, branch, from_branch="main")
            except Exception as e:
                if "already exists" not in str(e).lower():
                    self.log.warning("branch_create_warning", error=str(e))

            commit_sha = client.commit_files(
                repo_id=repo_id,
                branch=branch,
                files={repo_path: yaml_config.encode("utf-8")},
                message=f"Add {layer} config for {table_name} (agent, ticket {ticket_id})",
            )

            test_banner = ""
            if tests_passed is True:
                test_banner = "\n\n**✅ All agent DQ tests passed.**\n"
            elif tests_passed is False:
                test_banner = "\n\n**❌ Some agent DQ tests failed — review before merge.**\n"

            description = (
                f"Auto-generated by the data-platform agent for ticket "
                f"#{ticket_id}.\n\n- Table: `{schema}.{table_name}`\n"
                f"- Layer: {layer}\n- Config: `{repo_path}`\n"
                f"{test_banner}\n{test_md}"
            )

            pr_id = client.open_pull_request(
                repo_id=repo_id,
                source_branch=branch,
                target_branch="main",
                title=f"[agent] Add {table_name} ({layer})",
                description=description,
                work_item_ids=[int(ticket_id)] if ticket_id and str(ticket_id).isdigit() else None,
                auto_complete_with=(
                    os.environ.get("ADO_AUTO_COMPLETE_OBJECT_ID")
                    if tests_passed is not False
                    else None
                ),
            )
            if tests_passed is False:
                names = "\n".join(f"- {name}" for name in failed_checks)
                client.comment_on_pull_request(
                    repo_id,
                    pr_id,
                    "Post-build data-quality checks failed. Auto-complete has "
                    f"been disabled pending review.\n\n{names}",
                )

            org = os.environ.get("AZURE_DEVOPS_ORG_URL", "").rstrip("/")
            project = os.environ.get("AZURE_DEVOPS_PROJECT", "")
            pr_url = f"{org}/{project}/_git/{repo_name}/pullrequest/{pr_id}" if org else str(pr_id)

            out = {
                "pr_id": pr_id,
                "pr_url": pr_url,
                "repo": repo_name,
                "branch": branch,
                "path": repo_path,
                "commit": commit_sha,
            }
            self.log.info("open_pr_complete", **out)
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.COMPLETED,
                output=out,
                artifacts={"pull_request": out},
            )
        except Exception as e:
            self.log.error("open_pr_failed", error=str(e), exc_info=True)
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=f"open_pr failed: {e}",
            )

    @staticmethod
    def _pr_repo_path(context: AgentContext) -> str:
        """Return the routed YAML path relative to the engagement repo root."""
        root_value = os.environ.get("REPO_PATH") or context.artifacts.get("repo_path")
        if not root_value:
            raise ValueError("REPO_PATH (or the repo_path context artifact) is required")

        root = Path(root_value).expanduser().resolve()
        uploads = context.artifacts.get("yaml_uploads") or []
        local_value = uploads[0].get("local_path") if uploads else None
        if not local_value:
            raise ValueError("yaml_uploads must contain the routed target path")

        local_path = Path(local_value).expanduser().resolve()
        try:
            relative = local_path.relative_to(root)
        except ValueError as e:
            raise ValueError(
                f"routed YAML path {local_path} is outside engagement repo {root}"
            ) from e
        return relative.as_posix()

    def _build_ado_prompt(self, task: str, context: AgentContext) -> str:
        """Build the ADO prompt."""
        prompt = f"## Request\n{task}\n\n"

        if context.ticket_id:
            prompt += f"## Current Ticket\nID: {context.ticket_id}\n\n"

        if "workflow_status" in context.artifacts:
            prompt += f"## Workflow Status\n{context.artifacts['workflow_status']}\n\n"

        if "artifacts_created" in context.artifacts:
            prompt += "## Artifacts Created\n"
            for artifact in context.artifacts["artifacts_created"]:
                prompt += f"- {artifact}\n"
            prompt += "\n"

        if "errors" in context.artifacts:
            prompt += f"## Errors Encountered\n{context.artifacts['errors']}\n\n"

        return prompt

    async def create_implementation_ticket(
        self,
        title: str,
        table_name: str,
        layer: str,
        mapping_file: str,
        context: AgentContext | None = None,
    ) -> AgentResult:
        """Create a ticket for a new table implementation.

        Args:
            title: Ticket title
            table_name: Name of the table
            layer: gold/silver/bronze
            mapping_file: Path to mapping file
            context: Execution context

        Returns:
            AgentResult with created ticket info
        """
        ctx = context or AgentContext(workflow_id="ado")

        description = f"""
## New Table Implementation

**Table:** {table_name}
**Layer:** {layer}
**Mapping File:** {mapping_file}

### Tasks
- [ ] Parse mapping file
- [ ] Generate YAML configuration
- [ ] Validate configuration
- [ ] Run integration tests
- [ ] Create PR

### Acceptance Criteria
- YAML configuration passes validation
- Integration tests pass
- Code review approved
"""

        task = f"""Create a User Story for implementing table '{table_name}':
- Title: {title}
- Description: {description}
- Tags: data-platform, automated, {layer}-layer
"""
        return await self.execute(task, ctx)

    async def update_progress(
        self,
        ticket_id: int,
        status: str,
        completed_tasks: list[str],
        in_progress_tasks: list[str],
        artifacts: list[str] | None = None,
        context: AgentContext | None = None,
    ) -> AgentResult:
        """Update ticket with progress.

        Args:
            ticket_id: Work item ID
            status: Current status
            completed_tasks: List of completed tasks
            in_progress_tasks: List of in-progress tasks
            artifacts: List of created artifacts
            context: Execution context

        Returns:
            AgentResult
        """
        completed_str = "\n".join(f"- [x] {t}" for t in completed_tasks)
        in_progress_str = "\n".join(f"- [ ] {t}" for t in in_progress_tasks)
        artifacts_str = "\n".join(f"- {a}" for a in (artifacts or []))

        comment = f"""## Agent Progress Update

**Status:** {status}

### Completed
{completed_str}

### In Progress
{in_progress_str}

### Artifacts
{artifacts_str if artifacts else "None yet"}
"""

        from ..tools.ado_tools import _get_client

        try:
            client = _get_client()
            work_item = client.get_work_item(ticket_id)
            states_by_name: dict[str, str] = {}
            try:
                valid_states = client.wit_client.get_work_item_type_states(
                    project=client.project,
                    type=work_item.type,
                )
                states_by_name = {
                    str(state.name).casefold(): str(state.name)
                    for state in valid_states
                    if getattr(state, "name", None)
                }
            except Exception as e:
                self.log.warning(
                    "work_item_state_discovery_failed",
                    id=ticket_id,
                    current=work_item.state,
                    error=str(e),
                )

            selected_state = states_by_name.get(status.casefold())
            if selected_state and selected_state != work_item.state:
                client.update_work_item(ticket_id, state=selected_state)
            elif not selected_state:
                self.log.warning(
                    "work_item_state_unavailable",
                    id=ticket_id,
                    requested=status,
                    current=work_item.state,
                    valid=sorted(states_by_name.values()),
                )
            client.add_comment(ticket_id, comment)
        except Exception as e:
            self.log.error("progress_update_failed", id=ticket_id, error=str(e), exc_info=True)
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                error=f"progress update failed: {e}",
            )

        output = {
            "work_item_id": ticket_id,
            "requested_state": status,
            "state": selected_state or work_item.state,
            "state_changed": bool(selected_state and selected_state != work_item.state),
        }
        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            output=output,
            artifacts={"progress_update": output},
        )
